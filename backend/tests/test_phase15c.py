"""Phase 15C: search resilience, source expansion (sitemaps, pages), full-text enrichment, research tasks (planner,
leases, retries, recovery, evidence checks), identity consolidation, audience-aware matching, end-to-end flows.
SYNTHETIC data only (invented brands, example.com URLs); no network, no real models."""

from __future__ import annotations

import json
import os
import uuid
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from sqlalchemy import text

from app.agents.search import CachedSearchProvider, ResilientSearchProvider, SearchError
from app.agents.search.base import MockSearchProvider, SearchResult, SearchUnavailable
from app.agents.search.searxng import SearxngSearchProvider
from app.crawler.pages import PageParseError, extract_article, parse_sitemap
from app.db import get_sessionmaker
from app.research.config import ResearchSettings
from app.research.service import ResearchService
from tests.crawler_helpers import FakeResolver, crawler_settings, make_fetcher
from tests.digest_helpers import q
from tests.processing_helpers import BASE_TIME, add_article, fixture_source, make_extractor, make_processor
from tests.search_helpers import add_registry_brand

NOW = BASE_TIME + timedelta(days=1)


def article_html(title: str, body: str, *, published: datetime = BASE_TIME, free: bool = True) -> str:
    ld = {"@context": "https://schema.org", "@type": "NewsArticle", "headline": title,
          "datePublished": published.isoformat(), "description": body[:120], "articleBody": body,
          **({} if free else {"isAccessibleForFree": False})}
    return (f"<html><head><title>{title}</title><meta name='description' content='{body[:100]}'>"
            f"<script type='application/ld+json'>{json.dumps(ld)}</script></head><body><article>"
            f"<p>{body}</p></article></body></html>")


LONG = (" The company said the campaign will run across Instagram and YouTube with beauty creators, and it will "
        "be supported by a festive sale for shoppers on its online store across major Indian cities.") * 3


# ----------------------------------------------------------------------------------------------- search
class Flaky:
    name = "flaky"

    def __init__(self, errors):
        self.errors, self.calls = list(errors), 0

    def search(self, query, k):
        self.calls += 1
        if self.errors:
            raise self.errors.pop(0)
        return [SearchResult(title="Result", url="https://news.example.com/a/1", snippet="s", domain="news.example.com")]


def test_resilient_search_retries_transient_errors_only():
    inner = Flaky([SearchError("timeout", transient=True)])
    assert len(ResilientSearchProvider(inner, max_attempts=2, min_interval=0).search("x", 3)) == 1 and inner.calls == 2
    inner = Flaky([SearchError("HTTP 429", transient=False)])
    with pytest.raises(SearchError):
        ResilientSearchProvider(inner, max_attempts=3, min_interval=0).search("x", 3)
    assert inner.calls == 1  # rate limited: never hammered


def test_search_cache_hits_and_never_caches_errors():
    inner = Flaky([SearchError("down", transient=False)])
    cached = CachedSearchProvider(inner, get_sessionmaker(), ttl_hours=1)
    with pytest.raises(SearchError):
        cached.search("Glowmint campaign", 3)
    assert len(cached.search("Glowmint campaign", 3)) == 1 and len(cached.search("Glowmint campaign", 3)) == 1
    assert inner.calls == 2 and q("SELECT count(*) FROM inference_cache WHERE task = 'web_search'") == [(1,)]


def test_searxng_blocked_upstream_is_an_error_not_an_empty_success():
    def handler(request):
        return httpx.Response(200, json={"results": [], "unresponsive_engines": [["bing", "CAPTCHA"]]})

    p = SearxngSearchProvider("http://searxng:8080", client=httpx.Client(transport=httpx.MockTransport(handler)))
    with pytest.raises(SearchError) as err:
        p.search("anything", 5)
    assert "unresponsive" in str(err.value)


# ----------------------------------------------------------------------------------------------- pages
def test_sitemap_parsing_and_unsafe_xml_refusal():
    xml = b"""<?xml version="1.0"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9"
      xmlns:news="http://www.google.com/schemas/sitemap-news/0.9">
      <url><loc>https://news.example.com/a/old</loc><news:news><news:publication_date>2026-12-01T10:00:00+05:30</news:publication_date>
      <news:title>Old story</news:title></news:news></url>
      <url><loc>https://news.example.com/a/new</loc><news:news><news:publication_date>2026-12-09T10:00:00+05:30</news:publication_date>
      <news:title><![CDATA[Glowmint &amp; co launch]]></news:title></news:news></url></urlset>"""
    items, total = parse_sitemap(xml, NOW, 10)
    assert total == 2 and items[0].url.endswith("/new") and "Glowmint" in items[0].title
    with pytest.raises(PageParseError):
        parse_sitemap(b'<?xml version="1.0"?><!DOCTYPE x [<!ENTITY e "boom">]><urlset/>', NOW, 10)


def test_article_extraction_keeps_text_but_never_restricted_content():
    page = extract_article(article_html("Glowmint launches serum", LONG).encode(), "text/html", NOW)
    assert page.extractor == "jsonld" and page.accessible and "beauty creators" in page.text
    paywalled = extract_article(article_html("Glowmint launches serum", LONG, free=False).encode(), "text/html", NOW)
    assert not paywalled.accessible and not paywalled.text


# ----------------------------------------------------------------------------------------------- content
def _content_service(handler, **over):
    from app.crawler.content import ContentService

    settings = crawler_settings(**over)
    return ContentService(get_sessionmaker(), settings, fetcher=make_fetcher(handler, settings), robots=None,
                          now=lambda: NOW)


def test_content_fetch_statuses_backoff_and_reclassification_flag():
    src = fixture_source()
    ok, gone, down = (add_article(src, f"Story {i}", "s", slug=f"c{i}") for i in range(3))
    with get_sessionmaker()() as s, s.begin():
        bid = s.execute(text("INSERT INTO brands (id, name, normalized_name) VALUES (gen_random_uuid(), 'Glowmint', "
                             "'glowmint') RETURNING id")).scalar()
        s.execute(text("INSERT INTO article_signals (id, article_id, brand_id, needs_classification, classified_at) "
                       "VALUES (gen_random_uuid(), :a, :b, false, now())"), {"a": ok, "b": bid})

    def handler(request):
        if request.url.path.endswith("/c0"):
            return httpx.Response(200, text=article_html("Story 0", LONG), headers={"content-type": "text/html"})
        if request.url.path.endswith("/c1"):
            return httpx.Response(410)
        return httpx.Response(503)

    report = _content_service(handler).run_cycle()
    assert (report.fetched, report.unavailable, report.failed) == (1, 1, 1)
    rows = dict(q("SELECT article_id, status FROM article_contents"))
    assert rows == {ok: "fetched", gone: "unavailable", down: "failed"}
    assert q("SELECT needs_classification FROM article_signals") == [(True,)]
    # the transient failure waits for its backoff; the permanent one is never retried
    assert _content_service(handler, content_retry_backoff_seconds=3600).run_cycle().considered == 0


def test_full_text_mentions_create_brand_links_incrementally():
    from app.processing.content_stage import process_contents

    add_registry_brand("Glowmint", description="Glowmint (synthetic)", industries=["beauty_personal_care"])
    src = fixture_source()
    aid = add_article(src, "Festive season roundup", "Brands prepare for the season.", slug="body")
    make_processor(extractor=make_extractor({"ORG": []})).run_cycle()
    assert q("SELECT count(*) FROM article_brands WHERE article_id = :a", a=aid) == [(0,)]
    with get_sessionmaker()() as s, s.begin():
        s.execute(text("INSERT INTO article_contents (article_id, status, extractor, text, text_chars, content_hash, "
                       "attempts, fetched_at) VALUES (:a, 'fetched', 'jsonld', :t, :n, 'h', 1, now())"),
                  {"a": aid, "t": "Glowmint launches an influencer campaign." + LONG, "n": 400})
    report = process_contents(get_sessionmaker(), make_extractor({"ORG": []}), limit=5)
    assert report.articles == 1 and report.links_added == 1
    assert q("SELECT source_field FROM article_entities WHERE article_id = :a AND resolution = 'linked'", a=aid) == \
        [("content",)]
    assert process_contents(get_sessionmaker(), make_extractor({"ORG": []}), limit=5).articles == 0  # idempotent


# ----------------------------------------------------------------------------------------------- research
def research_settings(**over) -> ResearchSettings:
    return ResearchSettings(**({"database_url": os.environ["DATABASE_URL"], "research_retry_backoff_seconds": 60,
                                "research_max_attempts": 2, "research_demand_min_count": 2} | over))


def research(search=None, handler=None, resolver=None, **over) -> ResearchService:
    fetcher = make_fetcher(handler or (lambda r: httpx.Response(404)), crawler_settings(), resolver or FakeResolver())
    return ResearchService(get_sessionmaker(), research_settings(**over), search=search, fetcher=fetcher, robots=None,
                           now=lambda: NOW)


def enqueue(kind, key, params, **ids):
    from app.research.planner import Proposal, enqueue as _enqueue

    with get_sessionmaker()() as s, s.begin():
        return _enqueue(s, Proposal(kind, key, 50, params, **ids), origin="admin", requested_by="test")


def results(*urls):
    return [SearchResult(title=f"Title {i}", url=u, snippet="snippet", domain=httpx.URL(u).host)
            for i, u in enumerate(urls)]


def test_search_and_ingest_only_accepts_verified_public_pages():
    good = "https://press.example.net/2026/12/glowmint-campaign"
    old = "https://press.example.net/2026/01/glowmint-old-story"
    other = "https://press.example.net/2026/12/unrelated-story-here"
    private = "https://intranet.example.org/2026/12/glowmint-leak"
    pages = {good: article_html("Glowmint launches influencer campaign", "Glowmint" + LONG),
             old: article_html("Glowmint old campaign", "Glowmint" + LONG, published=BASE_TIME - timedelta(days=300)),
             other: article_html("Another brand launches campaign", LONG)}

    def handler(request):
        html = pages.get(str(request.url))
        return httpx.Response(200, text=html, headers={"content-type": "text/html"}) if html else httpx.Response(404)

    bid = add_registry_brand("Glowmint", description="Glowmint (synthetic)", industries=["beauty_personal_care"])
    from tests.matching_helpers import add_event

    seed = add_article(fixture_source(), "Glowmint teases a campaign", None)
    eid = add_event(bid, "Glowmint campaign", signal="influencer_campaign", articles=[seed], status="candidate")
    with get_sessionmaker()() as s, s.begin():
        s.execute(text("UPDATE events SET review_source = 'auto_policy' WHERE id = :e"), {"e": eid})
    enqueue("event_investigation", "t1", {"brand_name": "Glowmint"}, brand_id=bid, event_id=eid)
    search = MockSearchProvider(results(good, old, other, private, "https://www.instagram.com/p/xyz",
                                        "https://news.example.com/"))
    svc = research(search, handler, FakeResolver({"intranet.example.org": ["10.0.0.5"]}),
                   research_fetches_per_task=6)
    assert svc.run_cycle(plan=False).outcomes == {"succeeded": 1}
    res = q("SELECT result FROM research_tasks")[0][0]
    assert res["ingested"] == 1 and res["rejected"] == {"outside_evidence_window": 1, "brand_not_mentioned": 1,
                                                       "unsafe_url": 1}
    assert {t["tool"] for t in res["trace"]} == {"search", "fetch"} and '"text":' not in json.dumps(res["trace"])
    art = q("SELECT a.url, a.processing_status, src.origin, src.is_active, c.status FROM articles a "
            "JOIN sources src ON src.id = a.source_id JOIN article_contents c ON c.article_id = a.id")
    assert art == [(good, "pending", "research", False, "fetched")]


def test_research_queue_lease_recovery_retry_and_terminal_states():
    tid = enqueue("brand_discovery", "g1", {"query": "brand influencer campaign"})
    svc = research(Flaky([SearchError("timeout", transient=True)] * 10), research_max_attempts=2)
    task = svc.claim()
    assert task.id == tid and svc.claim() is None  # leased: no second worker gets it
    with get_sessionmaker()() as s, s.begin():  # the worker "crashes": lease expires
        s.execute(text("UPDATE research_tasks SET lease_until = now() - interval '1 minute'"))
    assert svc.recover() == 1 and q("SELECT status, attempts FROM research_tasks") == [("queued", 1)]
    task = svc.claim()
    assert svc.run_task(task) == "failed"  # second attempt exhausts the budget (transient errors are retried)
    assert q("SELECT status, error LIKE '%attempts exhausted%' FROM research_tasks") == [("failed", True)]
    enqueue("brand_discovery", "g2", {"query": "q"})
    first = research(Flaky([SearchError("timeout", transient=True)]), research_max_attempts=3)
    assert first.run_task(first.claim()) == "retry"
    assert q("SELECT status, next_attempt_at > now() FROM research_tasks WHERE dedup_key = 'g2'") == [("queued", True)]


def test_research_without_search_provider_is_skipped_not_failed():
    enqueue("niche_discovery", "n1", {"category": "beauty", "label": "Beauty"})
    assert research(None).run_cycle(plan=False).outcomes == {"skipped": 1}
    assert q("SELECT result->>'summary' FROM research_tasks") == [("search provider unavailable",)]


def test_research_rejects_ids_that_do_not_exist_or_moved():
    from app.research.planner import Proposal, enqueue as _enqueue

    bid = add_registry_brand("Glowmint", description="x", industries=["beauty_personal_care"])
    enqueue("brand_enrichment", "e1", {"brand_name": "Glowmint"}, brand_id=bid)
    with get_sessionmaker()() as s, s.begin():
        s.execute(text("UPDATE brands SET is_active = false WHERE id = :b"), {"b": bid})
    with pytest.raises(Exception):  # fabricated brand id: rejected by the database (FK), never stored
        with get_sessionmaker()() as s, s.begin():
            _enqueue(s, Proposal("brand_enrichment", "e2", 50, {}, brand_id=uuid.uuid4()), origin="admin")
    assert research(MockSearchProvider()).run_cycle(plan=False).outcomes == {"skipped": 1}
    assert q("SELECT result->>'summary' FROM research_tasks") == [("brand is inactive",)]


def test_planner_dedups_cools_down_and_uses_only_aggregate_demand():
    from app.research.planner import plan
    from tests.matching_helpers import add_creator

    for i in range(3):
        add_creator(f"b{i}@example.com", ["beauty"], keywords=["skincare"])
    add_creator("solo@example.com", ["gaming"])  # below k: never visible in aggregated tasks
    # aggregation only; label-only cold-start tasks (Phase 15D) are covered in test_phase15d
    st = research_settings(research_demand_min_count=3, research_niche_cold_start=False)
    with get_sessionmaker()() as s, s.begin():
        first = plan(s, st, NOW)
    with get_sessionmaker()() as s, s.begin():
        second = plan(s, st, NOW)
    assert first.planned.get("niche_discovery") == 1 and first.planned.get("brand_discovery") == 2
    assert second.planned == {} and second.skipped_active >= 3  # identical tasks are never queued twice
    params = q("SELECT params FROM research_tasks WHERE kind = 'niche_discovery'")[0][0]
    assert params["category"] == "beauty" and params["demand"]["creators"] == 3
    dump = json.dumps([r[0] for r in q("SELECT params FROM research_tasks")])
    assert "@example.com" not in dump and "gaming" not in dump
    with get_sessionmaker()() as s, s.begin():  # finished with no finding: same keys cool down
        s.execute(text("UPDATE research_tasks SET status = 'no_finding', finished_at = :t"), {"t": NOW})
    with get_sessionmaker()() as s, s.begin():
        assert plan(s, st, NOW + timedelta(hours=1)).planned == {}
    from app.research.planner import _cooldown_ok

    with get_sessionmaker()() as s:  # one empty result doubles the 72 h cooldown
        key = q("SELECT dedup_key FROM research_tasks WHERE kind = 'niche_discovery'")[0][0]
        assert not _cooldown_ok(s, key, NOW + timedelta(hours=100), 72)
        assert _cooldown_ok(s, key, NOW + timedelta(hours=150), 72)


# ----------------------------------------------------------------------------------------------- identity
def _brand(name, *, domain=None, state="provisional", aliases=()):
    with get_sessionmaker()() as s, s.begin():
        bid = s.execute(text("""INSERT INTO brands (id, name, normalized_name, canonical_domain, website,
                                verification_state, discovery_method)
                                VALUES (gen_random_uuid(), :n, lower(:n), :d, :w, :v, 'auto') RETURNING id"""),
                        {"n": name, "d": domain, "w": f"https://{domain}/" if domain else None, "v": state}).scalar()
        for a in aliases:
            s.execute(text("INSERT INTO brand_aliases (id, brand_id, alias, normalized_alias) "
                           "VALUES (gen_random_uuid(), :b, :a, lower(:a))"), {"b": bid, "a": a})
    return bid


def _co_mention(*brand_ids):
    aid = add_article(fixture_source(), "Shared story", "s")
    with get_sessionmaker()() as s, s.begin():
        for i, b in enumerate(brand_ids):
            ent = s.execute(text("""INSERT INTO article_entities (id, article_id, name, normalized_name, entity_type,
                                    source_field, start_offset, end_offset, extraction_method, resolution, brand_id)
                                    VALUES (gen_random_uuid(), :a, :n, :n, 'brand', 'title', :i, :j, 'known_brand_matcher',
                                            'linked', :b) RETURNING id"""),
                            {"a": aid, "n": f"m{i}", "i": i * 10, "j": i * 10 + 2, "b": b}).scalar()
            s.execute(text("INSERT INTO article_brands (id, article_id, brand_id, link_method, evidence_entity_id) "
                           "VALUES (gen_random_uuid(), :a, :b, 'exact_name', :e)"), {"a": aid, "b": b, "e": ent})


def test_identity_conflicts_never_merge_on_similarity_alone():
    from app.identity import find_conflicts

    a, b = _brand("Hamvio"), _brand("Hamvio Digital Media")
    _co_mention(a, b)
    with get_sessionmaker()() as s:
        (c,) = find_conflicts(s)
    assert "name_prefix" in c.basis and not c.auto_mergeable


def test_merge_preserves_history_and_flows_through_relinking():
    from app.identity import find_conflicts, merge_brands
    from app.processing.linking import relink

    keep = _brand("Hamvio", domain="hamvio.example.com", state="website_verified")
    dup = _brand("Hamvio Digital Media", domain="hamvio.example.com", state="website_verified", aliases=["HDM"])
    _co_mention(keep, dup)
    with get_sessionmaker()() as s:
        (c,) = find_conflicts(s)
    assert c.auto_mergeable and "same_domain" in c.basis
    enqueue("identity_resolution", "id1", {"brand_a": str(min(keep, dup, key=str)), "brand_b": str(max(keep, dup, key=str))})
    assert research(MockSearchProvider()).run_cycle(plan=False).outcomes == {"succeeded": 1}
    merged = q("SELECT name, is_active, merged_into_id IS NOT NULL FROM brands ORDER BY name")
    assert merged == [("Hamvio", True, False), ("Hamvio Digital Media", False, True)]
    assert {a for (a,) in q("SELECT alias FROM brand_aliases WHERE brand_id = :b", b=keep)} >= \
        {"Hamvio Digital Media", "HDM"}
    assert q("SELECT method, actor FROM brand_merges") == [("auto_domain", "research")]
    assert q("SELECT count(*) FROM brands") == [(2,)]  # nothing deleted
    with get_sessionmaker()() as s, s.begin():
        with pytest.raises(Exception):
            merge_brands(s, dup, keep, method="manual", evidence={}, actor="test")  # already merged
    aid = add_article(fixture_source(), "HDM launches creator campaign", None)
    make_processor(extractor=make_extractor({"ORG": []})).run_cycle()
    relink(get_sessionmaker())
    assert q("SELECT brand_id FROM article_brands WHERE article_id = :a", a=aid) == [(keep,)]


# ----------------------------------------------------------------------------------------------- matching m15.2
def _facts(**kw):
    from app.matching.scoring import EventFacts

    base = dict(brand_industries={"technology_software": "Software"})
    base.update(kw)
    industries = base.pop("brand_industries")
    return EventFacts(uuid.uuid4(), uuid.uuid4(), "Sparkfield", True, industries, frozenset(), "accepted", "auto",
                      "marketing_campaign", "Sparkfield launches AI tools for marketers", None, (), NOW, None, None,
                      None, False, False, None, (), **base)


def _creator(cats, keywords=(), desc=None):
    from app.matching.scoring import CreatorFacts

    return CreatorFacts(uuid.uuid4(), tuple(cats), tuple(keywords), frozenset(), {}, 5000, content_description=desc)


def _fit(creator, ev, sem=None):
    from app.matching.config import DEFAULT_CONFIG
    from app.matching.scoring import Similarities, Taxonomy, compatibility_score, fit_reasons

    compat = compatibility_score(creator, ev, Similarities(event=sem), Taxonomy(), DEFAULT_CONFIG)
    return compat, fit_reasons(creator, ev, compat, DEFAULT_CONFIG)


def test_business_audience_needs_business_creators_not_a_blanket_block():
    ev = _facts(audience="business", marketing_relevance="plausible")
    assert "audience_mismatch_business" in _fit(_creator(["technology"], ["smartphones"]), ev)[1]
    assert _fit(_creator(["technology"], ["marketing", "saas"]), ev)[1] == []
    assert _fit(_creator(["technology"], [], "Reviews of AI tools for startups"), ev)[1] == []


def test_unlikely_activity_and_broad_category_only_are_excluded():
    assert "not_creator_marketing_activity" in _fit(_creator(["technology"], ["saas"]),
                                                    _facts(marketing_relevance="unlikely"))[1]
    manual = _facts(marketing_relevance="unlikely", review_source="manual")
    assert "not_creator_marketing_activity" not in _fit(_creator(["technology"], ["saas"]), manual)[1]
    inferred = _facts(brand_industries={"beauty_personal_care": "Beauty"},
                      inferred_industries=frozenset({"beauty_personal_care"}))
    compat, reasons = _fit(_creator(["beauty"]), inferred, sem=0.9)
    assert reasons == []  # semantic relevance is a specific rationale
    compat, reasons = _fit(_creator(["beauty"]), inferred, sem=0.1)
    assert compat.score < 40 or "broad_category_only" in reasons
    corroborated = _facts(brand_industries={"beauty_personal_care": "Beauty"},
                          inferred_industries=frozenset({"beauty_personal_care"}),
                          context_industries={"beauty_personal_care": "Beauty"})
    from app.matching.config import DEFAULT_CONFIG
    from app.matching.scoring import has_rationale

    compat, _ = _fit(_creator(["beauty"]), corroborated, sem=0.1)
    assert has_rationale(compat, DEFAULT_CONFIG) == (True, "corroborated_industry_fit")


def test_event_context_industry_replaces_a_wrong_inferred_brand_industry():
    ev = _facts(brand_industries={"education": "Education"}, inferred_industries=frozenset({"education"}),
                context_industries={"technology_software": "Software"})
    compat, _ = _fit(_creator(["technology"]), ev)
    assert compat.features["category"]["brand_industry"] == "technology_software"
    assert compat.features["category"]["industry_source"] == "event_context"
    curated = _facts(brand_industries={"education": "Education"}, context_industries={"technology_software": "S"})
    assert _fit(_creator(["technology"]), curated)[0].features["category"]["industry_source"] == "brand"


# ----------------------------------------------------------------------------------------------- agent
def test_agent_task_brief_runs_as_research_task():
    from app.agents.llm.mock import text as llm_text
    from tests.agent_helpers import make_agent

    agent, _ = make_agent([llm_text("I cannot help")] * 3)
    agent.task_brief = "find coverage of Glowmint's campaign"
    agent.objective = f"objective. Research task: {agent.task_brief}"
    report = agent.run()
    assert q("SELECT agent_type FROM agent_runs WHERE id = :r", r=report.run_id) == [("research_task",)]
    assert report.status in ("failed", "no_finding", "budget_exhausted")
    assert q("SELECT count(*) FROM discovery_candidates") == [(0,)]  # nothing stored without valid evidence


# ----------------------------------------------------------------------------------------------- end to end
def _run_pipeline(now):
    from app.signals.config import SignalSettings
    from app.signals.service import SignalService
    from tests.matching_helpers import matcher

    make_processor(extractor=make_extractor({"ORG": []})).run_cycle()
    SignalService(get_sessionmaker(), SignalSettings(database_url=os.environ["DATABASE_URL"],
                                                     signals_llm_provider="off"), llm=False).run_cycle(now=now)
    matcher().run(now=now)


def test_crawler_and_research_discoveries_both_reach_creator_matching():
    from app.crawler.service import RssCrawler
    from tests.crawler_helpers import add_source
    from tests.matching_helpers import add_creator, leads_of, seed_niches

    seed_niches()
    add_registry_brand("Glowmint", description="Glowmint skincare (synthetic)", industries=["beauty_personal_care"])
    add_registry_brand("Petalra", description="Petalra cosmetics (synthetic)", industries=["beauty_personal_care"])
    creator = add_creator("beauty@example.com", ["beauty"], keywords=["serum", "skincare"])
    # 1. crawler-originated: a news sitemap source (page fetched for the full text)
    sm_url = "https://sitemap.example.com/news-sitemap.xml"
    story = "https://sitemap.example.com/2026/12/glowmint-serum-creators"
    sitemap = (f'<?xml version="1.0"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9" '
               f'xmlns:news="http://www.google.com/schemas/sitemap-news/0.9"><url><loc>{story}</loc><news:news>'
               f'<news:publication_date>{BASE_TIME.isoformat()}</news:publication_date><news:title>Glowmint launches '
               f'influencer campaign with 50 beauty creators</news:title></news:news></url></urlset>')
    pages = {sm_url: (sitemap, "application/xml"),
             story: (article_html("Glowmint launches influencer campaign with 50 beauty creators",
                                  "Glowmint will work with skincare creators for its new vitamin C serum." + LONG),
                     "text/html")}

    def handler(request):
        body = pages.get(str(request.url))
        return httpx.Response(200, text=body[0], headers={"content-type": body[1]}) if body else httpx.Response(404)

    sid = add_source("SYNTHETIC sitemap", sm_url, source_type="sitemap")
    with get_sessionmaker()() as s, s.begin():
        s.execute(text("UPDATE sources SET crawl_config = '{\"fetch_full_text\": true}' WHERE id = :s"), {"s": sid})
    settings = crawler_settings()
    crawler = RssCrawler(get_sessionmaker(), settings, fetcher=make_fetcher(handler, settings), now=lambda: NOW)
    crawler.run_cycle(force=True)
    assert q("SELECT count(*) FROM article_contents WHERE status = 'fetched'") == [(1,)]
    # 2. research-originated: a search lead verified and ingested by a research task
    found = "https://wire.example.com/2026/12/petalra-ambassador"
    pages[found] = (article_html("Petalra ropes in actor Mira Kapoor as brand ambassador",
                                 "Petalra skincare serum campaign with creators." + LONG), "text/html")
    enqueue("brand_discovery", "g1", {"query": "skincare brand ambassador"})
    out = research(MockSearchProvider(results(found)), handler).run_cycle(plan=False)
    assert out.outcomes == {"succeeded": 1}, q("SELECT result FROM research_tasks")
    _run_pipeline(NOW + timedelta(days=1))
    brands = {r["event_name"].split()[0] for r in leads_of(creator)}
    assert brands == {"Glowmint", "Petalra"}, leads_of(creator)
