"""Phase 15A: brand candidate lifecycle, filtering, identity resolution, automatic registration, enrichment, website
verification, incremental relinking, worker integration and admin observability. SYNTHETIC data only (example.com
URLs, invented brand names); no network, no real models."""

from __future__ import annotations

import os
import threading
import uuid
from dataclasses import dataclass

import pytest
from sqlalchemy import text

from app.agents.llm import LLMError
from app.agents.llm.mock import MockProvider
from app.agents.llm.mock import text as llm_text
from app.agents.search import MockSearchProvider, SearchResult
from app.brand_discovery.config import BrandDiscoverySettings
from app.brand_discovery.rules import MentionEvidence, Policy, assess, hard_rule, identity_base
from app.brand_discovery.service import DISCOVERY_LOCK_KEY, BrandDiscoveryService
from app.db import get_engine, get_sessionmaker
from tests.conftest import csrf_headers
from tests.digest_helpers import q
from tests.processing_helpers import add_article, add_brand, fixture_source, make_extractor, make_processor

NER = {"ORG": ["Zentrova", "Zentrova Foods", "Quillora", "Quillora Ltd", "Brixel", "Sensex", "EU", "Rupee", "AI",
               "Velmora", "Velmora Motors", "Velmora Electronics", "Nordhaven", "Harlo Pay", "Kestrel Nine",
               "Dravik"],
       "PRODUCT": []}


def settings(**over) -> BrandDiscoverySettings:
    return BrandDiscoverySettings(**({"database_url": os.environ["DATABASE_URL"],
                                      "brand_enrichment_llm_provider": "off", "brand_discovery_retry_backoff_seconds": 0}
                                     | over))


def service(**kw) -> BrandDiscoveryService:
    llm = kw.pop("llm", False)
    return BrandDiscoveryService(get_sessionmaker(), settings(**kw.pop("settings", {})), llm=llm, **kw)


def process(*articles: tuple[str, str | None]) -> list[uuid.UUID]:
    src = fixture_source()
    ids = [add_article(src, t, s, hours=i) for i, (t, s) in enumerate(articles)]
    make_processor(extractor=make_extractor(NER)).run_cycle()
    return ids


def ev(text_: str, name: str, article="a1", source="s1", field="title") -> MentionEvidence:
    start = text_.index(name)
    return MentionEvidence(str(uuid.uuid4()), article, source, name, field, start, start + len(name), text_)


def brand_rows():
    return q("SELECT name, discovery_method, verification_state, is_active FROM brands ORDER BY name")


# ------------------------------------------------------------------------------------------------ rules (pure)
@pytest.mark.parametrize("name,reason", [
    ("AI", "generic_term"), ("EU", "public_institution"), ("Sensex", "financial_index_or_market_term"),
    ("BSE Sensex", "financial_index_or_market_term"), ("Rupee", "financial_index_or_market_term"),
    ("IPO", "financial_index_or_market_term"), ("CMO", "generic_term"), ("Chennai", "place_name"),
    ("Madras High Court", "public_institution"), ("Indian Super League", "event_or_property"),
    ("Digital Head", "job_title_or_generic_phrase"), ("Founder and Partner", "job_title_or_generic_phrase"),
    ("Brand Marketing at Shaadi.com", "extraction_noise_phrase"), ("The FICCI-EY 2026", "dated_title_number_or_event"),
    ("Social Samosa", "publisher_or_section"), ("Explained", "generic_term"),
])
def test_noise_names_are_rejected_deterministically(name, reason):
    from app.normalization import normalize_name

    assert hard_rule(name, normalize_name(name), {"social samosa"}) == reason


def test_commercial_context_accepts_and_generic_mentions_stay_uncertain():
    acc = assess("Zentrova", "zentrova", [ev("Zentrova launches plant-based snack range for Gen Z", "Zentrova")],
                 publishers=set())
    assert acc.outcome == "accept" and "subject_marketing_verb" in acc.evidence[0]["signals"]
    assert acc.identity_verification == "article_evidence" and acc.score >= Policy().min_register_score
    obj = assess("Quillora", "quillora", [ev("Actor signs on as brand ambassador for Quillora, the haircare label",
                                             "Quillora", field="summary")], publishers=set())
    assert obj.outcome == "accept"
    weak = assess("Brixel", "brixel", [ev("Markets watch Brixel amid weak consumer demand", "Brixel")], publishers=set())
    assert weak.outcome == "uncertain" and weak.reasons == ["weak_commercial_context_only"]
    none = assess("Nordhaven", "nordhaven", [ev("Storm hits Nordhaven coast overnight", "Nordhaven")], publishers=set())
    assert none.outcome == "uncertain" and none.reasons == ["no_commercial_context"]


def test_people_and_surname_fragments_are_not_brands():
    person = assess("Dravik Rao", "dravik rao", [ev("Dravik Rao joins Zentrova as Head of Marketing", "Dravik Rao")],
                    publishers=set())
    assert person.outcome == "rejected" and person.reasons == ["likely_person"]
    text_ = "Zentrova has appointed Mira Dravik as CMO. Dravik brings a decade of brand experience."
    pos = text_.rindex("Dravik")
    surname = assess("Dravik", "dravik", [MentionEvidence("e", "a", "s", "Dravik", "summary", pos, pos + 6, text_)],
                     publishers=set())
    assert surname.outcome == "uncertain" and surname.reasons == ["possible_name_fragment"]


def test_invalid_evidence_offsets_are_ignored():
    bad = MentionEvidence("e", "a", "s", "Zentrova", "title", 0, 8, "Tampered launches new range")
    a = assess("Zentrova", "zentrova", [bad], publishers=set())
    assert a.outcome == "uncertain" and "invalid_evidence_ignored" in a.reasons and "no_valid_evidence" in a.reasons


def test_policy_version_changes_with_thresholds_and_identity_base():
    assert Policy().version == Policy().version != Policy(min_register_score=5).version
    assert identity_base("tvs motor company") == "tvs motor" == identity_base("the tvs motor india")


# ------------------------------------------------------------------------------------------------ lifecycle (DB)
def test_unseen_brand_is_discovered_registered_and_linked_without_rerunning_ner():
    a1, noise = process(("Zentrova launches plant-based snack range with creator campaign", "Zentrova said the range "
                         "targets Gen Z consumers."), ("Sensex falls as Rupee weakens; EU talks continue", None))
    assert q("SELECT count(*) FROM article_brands")[0][0] == 0  # unknown at processing time
    report = service().run_cycle()
    assert report.status == "ok" and report.registered == ["Zentrova"]
    assert brand_rows() == [("Zentrova", "auto", "provisional", True)]
    links = q("SELECT ab.article_id, ab.link_method FROM article_brands ab")
    assert links == [(a1, "exact_name")]
    assert q("SELECT count(*) FROM article_entities WHERE resolution = 'linked'")[0][0] == 2  # title + summary
    states = dict(q("SELECT normalized_name, status FROM brand_candidates"))
    assert states["zentrova"] == "registered" and states["sensex"] == states["rupee"] == states["eu"] == "rejected"
    decision = q("SELECT d.to_status, d.actor, d.reasons, d.policy_version FROM brand_discovery_decisions d "
                 "JOIN brand_candidates c ON c.id = d.candidate_id WHERE c.normalized_name = 'zentrova'")
    assert decision == [("registered", "pipeline", ["commercial_context"], Policy().version)]
    cand = q("SELECT identity_verification, website_verification, features->'evidence'->0->>'quote' FROM "
             "brand_candidates WHERE normalized_name = 'zentrova'")[0]
    assert cand[0] == "article_evidence" and cand[1] == "unavailable" and cand[2].startswith("Zentrova launches")


def test_repeated_cycles_are_idempotent():
    process(("Zentrova launches plant-based snack range with creator campaign", None))
    service().run_cycle()
    snapshot = lambda: [q(f"SELECT count(*) FROM {t}")[0][0] for t in (  # noqa: E731
        "brands", "brand_aliases", "article_brands", "brand_candidates", "brand_candidate_mentions",
        "brand_discovery_decisions", "brand_enrichments", "events")]
    before = snapshot()
    for _ in range(2):
        r = service().run_cycle()
        assert r.mentions_ingested == 0 and r.evaluated == 0 and r.registered == []
        assert r.relink["articles_changed"] == 0
    assert snapshot() == before


def test_second_article_resolves_to_the_same_brand_without_duplication():
    process(("Zentrova launches plant-based snack range with creator campaign", None))
    service().run_cycle()
    (second,) = process(("Zentrova expands snack range to 40 cities", None))
    assert q("SELECT b.name FROM article_brands ab JOIN brands b ON b.id = ab.brand_id WHERE ab.article_id = :a",
             a=second) == [("Zentrova",)]  # linked by the processor itself: the lexicon now knows the brand
    service().run_cycle()
    assert q("SELECT count(*) FROM brands")[0][0] == 1 and q("SELECT count(*) FROM article_brands")[0][0] == 2
    assert q("SELECT count(*) FROM brand_candidates WHERE normalized_name = 'zentrova'")[0][0] == 1


def test_new_evidence_promotes_an_uncertain_candidate():
    process(("Markets watch Brixel amid weak consumer demand", None))
    service().run_cycle()
    assert q("SELECT status FROM brand_candidates WHERE normalized_name = 'brixel'") == [("uncertain",)]
    process(("Brixel unveils its first wireless earbuds", None))
    report = service().run_cycle()
    assert report.registered == ["Brixel"]
    assert q("SELECT count(*) FROM article_brands ab JOIN brands b ON b.id = ab.brand_id WHERE b.name = 'Brixel'")[0][0] == 2
    assert [r[0] for r in q("SELECT to_status FROM brand_discovery_decisions d JOIN brand_candidates c ON "
                            "c.id = d.candidate_id WHERE c.normalized_name = 'brixel' ORDER BY d.created_at")] == \
        ["uncertain", "registered"]


def test_existing_and_inactive_brands_are_reused_never_duplicated_or_reactivated():
    add_brand("Nordhaven", active=False)  # deactivated by an administrator
    process(("Nordhaven launches a winter apparel line", None), ("Kestrel Nine partners with retailers", None))
    service().run_cycle()
    assert dict(q("SELECT normalized_name, status FROM brand_candidates"))["nordhaven"] == "ambiguous"
    assert q("SELECT is_active FROM brands WHERE name = 'Nordhaven'") == [(False,)]
    assert q("SELECT count(*) FROM brands WHERE normalized_name = 'nordhaven'")[0][0] == 1
    assert "matches_inactive_brand" in q("SELECT reasons FROM brand_candidates WHERE normalized_name = 'nordhaven'")[0][0]


def test_legal_suffix_variant_becomes_alias_of_auto_brand():
    process(("Quillora launches curl-care serum for creators", None))
    service().run_cycle()
    process(("Quillora Ltd appoints new chief marketing officer", None))
    report = service().run_cycle()
    assert report.registered == [] and report.aliases_added == 1
    assert q("SELECT alias FROM brand_aliases") == [("Quillora Ltd",)]
    assert dict(q("SELECT normalized_name, status FROM brand_candidates"))["quillora ltd"] == "matched_existing"
    assert q("SELECT attribute, method, status FROM brand_enrichments WHERE attribute = 'alias'") == \
        [("alias", "legal_suffix", "inferred")]


def test_group_name_prefixing_several_companies_is_ambiguous():
    process(("Velmora Motors launches an electric scooter", None), ("Velmora Electronics unveils a smartphone", None),
            ("Velmora launches a new brand campaign", None))
    service().run_cycle()
    states = dict(q("SELECT normalized_name, status FROM brand_candidates"))
    assert states["velmora motors"] == states["velmora electronics"] == "registered"
    assert states["velmora"] == "ambiguous"


def test_historical_mentions_are_relinked_when_registry_changes():
    a1, a2 = process(("Harlo Pay is mentioned in a fintech roundup", None), ("Fintech roundup cites Harlo Pay", None))
    service().run_cycle()  # weak evidence only: stays uncertain, nothing linked
    assert q("SELECT count(*) FROM article_brands")[0][0] == 0
    brand = add_brand("Harlo Pay")  # e.g. registered by an administrator, or a future evidence-backed registration
    r = service().run_cycle()
    assert r.relink["links_added"] == 2 and r.relink["full_scan"] is True
    assert {row[0] for row in q("SELECT article_id FROM article_brands WHERE brand_id = :b", b=brand)} == {a1, a2}
    with get_sessionmaker()() as s, s.begin():
        s.execute(text("UPDATE brands SET is_active = false WHERE id = :b"), {"b": brand})
    r = service().run_cycle()
    assert r.relink["links_removed"] == 2 and q("SELECT count(*) FROM article_brands")[0][0] == 0
    assert q("SELECT count(*) FROM article_entities WHERE resolution = 'linked'")[0][0] == 0


def test_relinked_brand_gets_event_candidates_from_stored_vectors():
    process(("Kestrel Nine signs creator collective for festive campaign", None),
            ("Kestrel Nine signs creator collective for festive campaign push", None))
    r = service().run_cycle()
    assert r.registered == ["Kestrel Nine"] and r.relink["links_added"] == 2
    assert r.relink["events_created"] == 1 and q("SELECT count(*) FROM event_articles")[0][0] == 2


def test_concurrent_cycle_is_refused_while_locked():
    with get_engine().connect() as conn:
        conn.execute(text("SELECT pg_advisory_lock(:k)"), {"k": DISCOVERY_LOCK_KEY})
        try:
            assert service().run_cycle().status == "busy"
        finally:
            conn.execute(text("SELECT pg_advisory_unlock(:k)"), {"k": DISCOVERY_LOCK_KEY})
            conn.commit()
    assert service().run_cycle().status == "ok"


def test_candidate_failure_is_isolated_and_retried_with_backoff(monkeypatch):
    process(("Zentrova launches plant-based snack range", None), ("Brixel unveils wireless earbuds", None))
    svc = service(settings={"brand_discovery_retry_backoff_seconds": 3600})
    original = svc._resolve_and_register

    def flaky(s, cand, a, report):
        if cand.normalized_name == "zentrova":
            raise RuntimeError("simulated failure postgresql://user:secret@db/x")
        return original(s, cand, a, report)

    monkeypatch.setattr(svc, "_resolve_and_register", flaky)
    report = svc.run_cycle()
    assert report.failures == 1 and report.registered == ["Brixel"]
    row = q("SELECT attempts, needs_evaluation, last_error, next_attempt_at > now() FROM brand_candidates "
            "WHERE normalized_name = 'zentrova'")[0]
    assert row[0] == 1 and row[1] is True and "secret" not in row[2] and row[3] is True
    assert service().run_cycle().registered == []  # still backing off
    with get_sessionmaker()() as s, s.begin():
        s.execute(text("UPDATE brand_candidates SET next_attempt_at = now() - interval '1 second'"))
    assert service().run_cycle().registered == ["Zentrova"]


def test_policy_change_requeues_unresolved_candidates():
    process(("Nordhaven launches a winter apparel line", None))
    service().run_cycle()
    assert q("SELECT status FROM brand_candidates") == [("registered",)]
    process(("Markets watch Brixel amid weak consumer demand", None))
    service().run_cycle()
    r = service(settings={"brand_discovery_min_register_score": 9}).run_cycle()
    assert r.requeued_for_policy == 1 and r.evaluated == 1  # only the unresolved one; registered stays


# ------------------------------------------------------------------------------------------------ enrichment
def test_rule_enrichment_is_stored_as_inferred():
    process(("Zentrova Foods launches healthy snacks range", "The D2C brand sells protein bars online."))
    service().run_cycle()
    rows = q("SELECT attribute, value, method, status FROM brand_enrichments ORDER BY attribute, value")
    assert ("industry", "food_beverage", "rule", "inferred") in rows
    assert ("business_model", "d2c", "rule", "inferred") in rows
    assert q("SELECT t.key FROM brand_classifications bc JOIN brand_taxonomy_terms t ON t.id = bc.term_id "
             "WHERE t.classification_type = 'industry'") == [("food_beverage",)]


def test_llm_is_used_only_when_rules_cannot_decide_and_is_cached():
    llm = MockProvider([llm_text('{"industry": "travel_hospitality"}')])
    process(("Kestrel Nine signs creator collective", None))
    report = service(llm=llm).run_cycle()
    assert report.llm_calls == 1 and len(llm.requests) == 1
    assert "untrusted" in llm.requests[0].system
    assert ("industry", "travel_hospitality", "llm", "inferred") in q(
        "SELECT attribute, value, method, status FROM brand_enrichments")
    assert q("SELECT count(*) FROM inference_cache")[0][0] == 1
    process(("Zentrova Foods launches healthy snacks range", None))  # decided by rules: no LLM call
    llm2 = MockProvider([])
    assert service(llm=llm2).run_cycle().llm_calls == 0 and llm2.requests == []


def test_llm_output_outside_the_closed_list_is_ignored():
    process(("Kestrel Nine signs creator collective", None))
    service(llm=MockProvider([llm_text('{"industry": "weapons; DROP TABLE brands"}')])).run_cycle()
    assert q("SELECT count(*) FROM brand_enrichments WHERE attribute = 'industry'")[0][0] == 0
    assert q("SELECT enriched_at IS NOT NULL FROM brand_candidates WHERE status = 'registered'") == [(True,)]


def test_unavailable_llm_keeps_brand_registered_and_gives_up_after_bounded_retries():
    process(("Kestrel Nine signs creator collective", None))
    down = MockProvider([LLMError("cannot reach Ollama", transient=True)] * 5)
    r = service(llm=down).run_cycle()
    assert r.registered == ["Kestrel Nine"] and r.llm_failures == 1 and r.enriched == 0
    for _ in range(2):
        service(llm=down).run_cycle()
    # 2 failing calls open the provider gate (Phase 15D); the 3rd attempt is skipped without a call but still counts,
    # so enrichment stays bounded (brand_enrichment_max_attempts) even when the provider never recovers
    assert len(down.requests) == 2
    from app import providers

    assert providers.gate("ollama").state == "open"
    assert q("SELECT enriched_at IS NOT NULL FROM brand_candidates WHERE status = 'registered'") == [(True,)]
    assert q("SELECT count(*) FROM brand_enrichments WHERE attribute = 'industry'")[0][0] == 0


# ------------------------------------------------------------------------------------------------ website verification
@dataclass
class FakeFetched:
    content: bytes
    content_type: str = "text/html; charset=utf-8"
    final_url: str = ""


class FakeFetcher:
    def __init__(self, pages: dict[str, bytes]):
        self.pages, self.urls = pages, []

    def fetch(self, url, **kw):
        from app.crawler.fetch import FetchError

        self.urls.append(url)
        if url not in self.pages:
            raise FetchError("not found", http_status=404)
        return FakeFetched(self.pages[url], final_url=url)


class AllowAll:
    def allowed(self, url):
        return True


def _web(fetcher):
    return lambda: (fetcher, AllowAll())


def test_website_is_verified_only_from_search_lead_plus_matching_homepage():
    search = MockSearchProvider([SearchResult("News", "https://news.example.com/zentrova", "", "news.example.com"),
                                 SearchResult("Zentrova", "https://www.zentrova.example/shop", "", "zentrova.example")])
    fetcher = FakeFetcher({"https://zentrova.example/": b"<html><head><title>Zentrova | Plant snacks</title>"
                           b"<meta name='description' content='Zentrova makes plant-based snacks.'></head>"
                           b"<body><p>Shop Zentrova snacks.</p></body></html>"})
    process(("Zentrova launches plant-based snack range", None))
    r = service(search=search, fetcher_factory=_web(fetcher)).run_cycle()
    assert r.websites_verified == 1 and fetcher.urls == ["https://zentrova.example/"]  # never news.example.com
    assert q("SELECT website, canonical_domain, verification_state, description FROM brands") == [
        ("https://zentrova.example/", "zentrova.example", "website_verified", "Zentrova makes plant-based snacks.")]
    assert q("SELECT website_verification FROM brand_candidates WHERE status = 'registered'") == [("verified",)]


def test_website_not_verified_when_page_does_not_name_the_brand_or_search_disabled():
    search = MockSearchProvider([SearchResult("x", "https://zentrova.example/", "", "zentrova.example")])
    fetcher = FakeFetcher({"https://zentrova.example/": b"<html><title>Domain for sale</title><p>Parked</p></html>"})
    process(("Zentrova launches plant-based snack range", None))
    service(search=search, fetcher_factory=_web(fetcher)).run_cycle()
    assert q("SELECT website, verification_state FROM brands") == [(None, "provisional")]
    assert q("SELECT website_verification FROM brand_candidates WHERE status = 'registered'") == [("not_found",)]


# ------------------------------------------------------------------------------------------------ worker + admin
def test_article_processor_worker_runs_discovery_after_each_cycle(monkeypatch):
    from app.workers import article_processor
    from tests.processing_helpers import HashingEmbeddingProvider
    from tests.processing_helpers import settings as proc_settings

    src = fixture_source()
    add_article(src, "Zentrova launches plant-based snack range with creator campaign")
    loader = lambda s, v: (HashingEmbeddingProvider(), make_extractor(NER))  # noqa: E731
    assert article_processor.run(proc_settings(), once=True, stop=threading.Event(), model_loader=loader,
                                 discovery_settings=settings()) == 0
    assert brand_rows() == [("Zentrova", "auto", "provisional", True)]
    assert q("SELECT count(*) FROM article_brands")[0][0] == 1
    last = q("SELECT value->>'registered' FROM pipeline_state WHERE key = 'brand_discovery_last_cycle'")
    assert last == [("1",)]


def test_discovery_job_runner_maps_results_and_busy():
    from app.workers.article_processor import _discovery_job

    process(("Zentrova launches plant-based snack range", None))
    result, code, _ = _discovery_job(service(), {"reconsider": True})
    assert code is None and result["registered"] == 1 and result["outcomes"]["registered"] == 1
    with get_engine().connect() as conn:
        conn.execute(text("SELECT pg_advisory_lock(:k)"), {"k": DISCOVERY_LOCK_KEY})
        try:
            assert _discovery_job(service(), {})[1] == "busy"
        finally:
            conn.execute(text("SELECT pg_advisory_unlock(:k)"), {"k": DISCOVERY_LOCK_KEY})
            conn.commit()


def test_admin_observability_and_audited_override(make_client):
    from tests.test_admin import make_admin

    process(("Zentrova launches plant-based snack range", None), ("Sensex falls in early trade", None))
    service().run_cycle()
    a = make_admin(make_client)
    summary = a.get("/admin/brand-discovery").json()
    assert summary["candidates"] == {"registered": 1, "rejected": 1} and summary["article_brand_links"] == 1
    assert summary["policy"]["version"] == Policy().version and summary["last_cycle"]["registered"] == 1
    page = a.get("/admin/brand-discovery/candidates?status=rejected").json()
    assert page["total"] == 1 and page["items"][0]["reasons"] == ["financial_index_or_market_term"]
    assert a.get("/admin/brand-discovery/candidates?status=bogus").status_code == 422
    cid = q("SELECT id FROM brand_candidates WHERE normalized_name = 'zentrova'")[0][0]
    detail = a.get(f"/admin/brand-discovery/candidates/{cid}").json()
    assert detail["mentions"][0]["title"].startswith("Zentrova") and detail["decisions"][0]["to_status"] == "registered"
    assert a.get(f"/admin/brand-discovery/candidates/{uuid.uuid4()}").status_code == 404
    sid = q("SELECT id FROM brand_candidates WHERE normalized_name = 'sensex'")[0][0]
    url = f"/admin/brand-discovery/candidates/{sid}/actions"
    assert a.post(url, json={"action": "reconsider"}).status_code == 403  # CSRF required
    assert a.post(url, json={"action": "delete"}, headers=csrf_headers(a)).status_code == 422
    r = a.post(url, json={"action": "reject"}, headers=csrf_headers(a))
    assert r.status_code == 200 and r.json()["candidate"]["reasons"] == ["admin_rejected"]
    assert q("SELECT action FROM admin_audit_log WHERE action LIKE 'brand_candidate.%'") == [("brand_candidate.reject",)]
    process(("Sensex falls again", None))
    service().run_cycle()  # new evidence does not override an administrator's rejection
    assert q("SELECT status, reasons FROM brand_candidates WHERE id = :c", c=sid) == [("rejected", ["admin_rejected"])]
    job = a.post("/admin/jobs", json={"kind": "brand_discovery", "reconsider": True}, headers=csrf_headers(a))
    assert job.status_code == 202 and job.json()["params"] == {"reconsider": True}
    assert a.post("/admin/jobs", json={"kind": "crawl", "reconsider": True}, headers=csrf_headers(a)).status_code == 422


def test_brand_api_exposes_verification_state(make_client):
    from tests.test_admin import make_admin

    process(("Zentrova launches plant-based snack range", None))
    service().run_cycle()
    a = make_admin(make_client)
    items = a.get("/admin/brands").json()["items"]
    assert [(b["name"], b["discovery_method"], b["verification_state"]) for b in items] == \
        [("Zentrova", "auto", "provisional")]


def test_enrichment_rule_change_replaces_only_previously_inferred_values():
    process(("Zentrova Foods launches healthy snacks range", None))
    service().run_cycle()
    with get_sessionmaker()() as s, s.begin():  # simulate an older ruleset's wrong inference
        b = s.execute(text("SELECT id FROM brands")).scalar()
        s.execute(text("INSERT INTO brand_enrichments (id, brand_id, attribute, value, method, status, policy_version) "
                       "VALUES (gen_random_uuid(), :b, 'industry', 'automotive', 'rule', 'inferred', 'old')"), {"b": b})
        s.execute(text("INSERT INTO brand_classifications (brand_id, term_id) SELECT :b, id FROM brand_taxonomy_terms "
                       "WHERE key IN ('automotive', 'b2c')"), {"b": b})  # b2c: as if set by an administrator
        s.execute(text("UPDATE brand_candidates SET features = features || '{\"enrichment_version\": \"enrich-1\"}'"))
    assert service().run_cycle().enriched == 1
    keys = {k for (k,) in q("SELECT t.key FROM brand_classifications bc JOIN brand_taxonomy_terms t ON t.id = bc.term_id")}
    assert keys == {"food_beverage", "b2c"}  # stale inference removed, non-inferred term kept
    assert service().run_cycle().enriched == 0  # current version: nothing to redo


def test_generic_context_words_do_not_decide_industry():
    from app.brand_discovery.enrich import infer_industry

    inf, _ = infer_industry("Orvane", ["Orvane joins AI platform data tools push for digital brands"])
    assert inf is None
    inf, _ = infer_industry("Orvane", ["Orvane launches jewellery and fashion collection"])
    assert inf is not None and inf.value == "fashion_apparel"
