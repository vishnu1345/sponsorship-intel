"""Phase 15D: event-driven creator matching, fair research scheduling, cold-start niche research, provider gates,
persisted rationale, synthetic-account isolation and the research agent path. SYNTHETIC data only (invented brands,
example.com URLs); no network, no real models (the live Ollama check is a separate script)."""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import time
import uuid
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from sqlalchemy import create_engine, text

from app import providers
from app.agents.llm.base import LLMError
from app.agents.llm.mock import call, text as llm_text
from app.agents.search.base import SearchResult
from app.db import get_sessionmaker
from app.legal import CURRENT_TERMS_VERSION
from app.matching.requests import process_due
from app.matching.service import MATCHING_LOCK_KEY
from app.matching.settings import MatchingSettings
from app.research.planner import Proposal, enqueue as planner_enqueue, plan
from app.research.scheduling import GROUPS, parse_shares, pick_group
from tests.conftest import csrf_headers, register_and_login
from tests.digest_helpers import q
from tests.matching_helpers import add_creator, beauty_world, matcher
from tests.processing_helpers import BASE_TIME
from tests.test_phase15c import LONG, article_html, research, research_settings

NOW = datetime.now(UTC)


@pytest.fixture(autouse=True)
def _no_coalesce_delay(monkeypatch):
    monkeypatch.setenv("MATCHING_REQUEST_COALESCE_SECONDS", "0")


def _settings(**over) -> MatchingSettings:
    return MatchingSettings(**({"database_url": os.environ["DATABASE_URL"], "matching_request_retry_seconds": 1}
                               | over))


def _drain(service=None, **over):
    service = service or matcher()
    engine = service.sessions.kw["bind"]
    return process_due(engine, service.sessions, service, _settings(**over), MATCHING_LOCK_KEY)


def _onboard(client, email, categories=("beauty",)) -> str:
    register_and_login(client, email)
    r = client.post("/users/profile", headers=csrf_headers(client), json={
        "display_name": email.split("@")[0], "categories": list(categories), "audience_size": 5000,
        "ig_handle": email.split("@")[0].replace("-", "_"), "accept_terms": True,
        "terms_version": CURRENT_TERMS_VERSION})
    assert r.status_code == 201
    return str(q("SELECT cp.id FROM creator_profiles cp JOIN users u ON u.id = cp.user_id WHERE u.email = :e",
                 e=email)[0][0])


# ------------------------------------------------------------------------------- 1. event-driven matching
def test_onboarding_queues_matching_and_the_worker_creates_leads_without_blocking_http(make_client):
    beauty_world()
    c = make_client()
    started = time.monotonic()
    pid = _onboard(c, "newcreator@example.com")
    http_s = time.monotonic() - started
    assert q("SELECT status, reasons, edits FROM creator_match_requests") == [("pending", ["onboarding"], 1)]
    assert q("SELECT count(*) FROM leads")[0][0] == 0  # the HTTP request did no inference / matching
    assert http_s < 5
    report = _drain()
    assert report.claimed == 1 and report.done == 1 and report.superseded == 0
    assert q("SELECT status, matching_run_id IS NOT NULL FROM creator_match_requests") == [("done", True)]
    assert q("SELECT trigger, scope->'creator_ids' FROM matching_runs") == [("creator", [pid])]
    assert q("SELECT count(*) FROM leads WHERE creator_id = :c AND status = 'active'", c=pid)[0][0] >= 1
    assert q("SELECT count(*) FROM creator_embeddings WHERE creator_profile_id = :c", c=pid)[0][0] == 1
    assert _drain().claimed == 0  # nothing left: idempotent


def test_rapid_edits_coalesce_and_unchanged_edits_do_not_queue(make_client):
    beauty_world()
    c = make_client()
    pid = _onboard(c, "editor@example.com")
    _drain()
    h = csrf_headers(c)
    put = lambda kw: c.put("/creators/me/matching-profile", headers=h, json={"keywords": kw, "niche_ids": []})  # noqa: E731
    for kw in (["serum"], ["serum", "sunscreen"], ["sunscreen"]):
        assert put(kw).status_code == 200
    assert q("SELECT status, reasons, edits FROM creator_match_requests WHERE status = 'pending'") == \
        [("pending", ["matching_profile"], 3)]
    assert put(["sunscreen"]).status_code == 200  # no change: no new request, no extra edit
    assert q("SELECT edits FROM creator_match_requests WHERE status = 'pending'") == [(3,)]
    r = c.post("/users/profile", headers=h, json={"display_name": "Renamed", "categories": ["beauty"],
                                                  "audience_size": 5000, "ig_handle": "editor"})
    assert r.status_code == 200  # display name / handle are not matching inputs: still one pending request
    assert q("SELECT edits FROM creator_match_requests WHERE status = 'pending'") == [(3,)]
    assert _drain().done == 1
    assert q("SELECT count(*) FROM creator_match_requests WHERE creator_profile_id = :c", c=pid)[0][0] == 2


def test_edit_during_a_run_supersedes_the_running_request_and_runs_again(make_client):
    beauty_world()
    c = make_client()
    _onboard(c, "racer@example.com")
    svc = matcher()
    original = svc.run

    def run_and_edit(**kw):  # the creator edits their profile while their match is running
        c.put("/creators/me/matching-profile", headers=csrf_headers(c), json={"keywords": ["haircare"],
                                                                              "niche_ids": []})
        return original(**kw)

    svc.run = run_and_edit
    report = _drain(svc)
    assert report.done == 1 and report.superseded == 1  # finished on the old profile: recorded as superseded
    assert q("SELECT status, (result->>'superseded')::bool FROM creator_match_requests ORDER BY requested_at") == \
        [("done", True), ("pending", None)]
    assert _drain().done == 1  # the newer profile is matched afterwards (runs are serialized by the lock)


def test_expired_lease_is_recovered_once_and_failures_retry_with_backoff(make_client):
    beauty_world()
    c = make_client()
    _onboard(c, "crash@example.com")
    with get_sessionmaker()() as s, s.begin():  # a worker claimed it and died
        s.execute(text("UPDATE creator_match_requests SET status = 'running', attempts = 1, "
                       "lease_until = now() - interval '1 minute'"))
    svc = matcher()
    svc.run = lambda **kw: (_ for _ in ()).throw(RuntimeError("embedding service down"))
    report = _drain(svc)
    assert report.recovered == 1 and report.retried == 1
    assert q("SELECT status, attempts, error FROM creator_match_requests") == [("pending", 2, "RuntimeError")]
    with get_sessionmaker()() as s, s.begin():
        s.execute(text("UPDATE creator_match_requests SET not_before = now()"))
    assert _drain(svc).failed == 1  # third attempt (default max 3) fails terminally
    assert q("SELECT status, attempts, finished_at IS NOT NULL FROM creator_match_requests") == [("failed", 3, True)]


def test_matching_requests_do_not_run_while_another_matching_run_holds_the_lock(make_client):
    beauty_world()
    _onboard(make_client(), "locked@example.com")
    engine = create_engine(os.environ["DATABASE_URL"].replace("postgresql://", "postgresql+psycopg://"))
    with engine.connect() as conn:
        assert conn.scalar(text("SELECT pg_try_advisory_lock(:k)"), {"k": MATCHING_LOCK_KEY})
        assert _drain().claimed == 0
        assert q("SELECT status FROM creator_match_requests") == [("pending",)]
        conn.execute(text("SELECT pg_advisory_unlock(:k)"), {"k": MATCHING_LOCK_KEY})
    engine.dispose()
    assert _drain().done == 1


# ------------------------------------------------------------------------------- 2. fair scheduling
def _queue(kind, n, prio, key="k"):
    with get_sessionmaker()() as s, s.begin():
        for i in range(n):
            planner_enqueue(s, Proposal(kind, f"{key}:{kind}:{i}", prio, {"query": "q"}), origin="planner")


def test_smooth_weighted_round_robin_matches_the_shares():
    shares = parse_shares("urgent:4,enrichment:2,discovery:2,sources:1")
    cur: dict = {}
    picks = [pick_group(cur, shares, set(shares)) for _ in range(90)]
    assert {g: picks.count(g) for g in shares} == {"urgent": 40, "enrichment": 20, "discovery": 20, "sources": 10}
    cur = {}
    picks = [pick_group(cur, shares, {"enrichment", "discovery"}) for _ in range(40)]  # work-conserving
    assert picks.count("enrichment") == picks.count("discovery") == 20
    with pytest.raises(ValueError):
        parse_shares("bogus:3")


def test_discovery_and_sources_run_despite_sustained_high_priority_enrichment():
    _queue("brand_enrichment", 40, 60)
    _queue("brand_discovery", 3, 30)
    _queue("niche_discovery", 2, 45)
    _queue("source_discovery", 2, 20)
    svc = research(None, research_fair_shares="urgent:4,enrichment:2,discovery:2,sources:1")
    kinds = []
    for _ in range(18):
        t = svc.claim()
        kinds.append(t.kind)
        _queue("brand_enrichment", 1, 60, key=f"more{len(kinds)}")  # enrichment keeps arriving
    groups = [GROUPS[k] for k in kinds]
    assert groups.count("discovery") >= 4 and groups.count("sources") >= 2 and groups.count("enrichment") >= 6
    assert {"brand_discovery", "niche_discovery", "source_discovery"} <= set(kinds)
    served = q("SELECT value->'served' FROM pipeline_state WHERE key = 'research_fair_state'")[0][0]
    assert sum(served.values()) == 18


def test_urgent_tasks_keep_strict_priority_and_aging_orders_within_a_group():
    _queue("brand_enrichment", 3, 60)
    with get_sessionmaker()() as s, s.begin():
        planner_enqueue(s, Proposal("brand_discovery", "admin:x", 90, {"query": "q"}), origin="admin")
        planner_enqueue(s, Proposal("brand_enrichment", "old", 40, {"brand_name": "x"}), origin="planner")
        s.execute(text("UPDATE research_tasks SET created_at = now() - interval '48 hours' WHERE dedup_key = 'old'"))
    svc = research(None)
    assert svc.claim().kind == "brand_discovery"  # urgent (admin) first, whatever the group shares say
    first_enrichment = next(t for t in iter(svc.claim, None) if t.kind == "brand_enrichment")
    assert q("SELECT dedup_key FROM research_tasks WHERE id = :i", i=first_enrichment.id) == [("old",)]  # 40+40 > 60


def test_without_search_only_search_free_tasks_are_claimed_and_planned():
    _queue("brand_discovery", 2, 50)
    _queue("source_discovery", 1, 20)
    from tests.test_phase15c import Flaky

    svc = research(Flaky([]))
    providers.gate("search").configured = False  # provider down / disabled at runtime
    svc.search.gate = providers.gate("search")
    assert svc.claim().kind == "source_discovery" and svc.claim() is None
    add_creator("genuine@example.com", ["beauty"])
    with get_sessionmaker()() as s, s.begin():
        rep = plan(s, research_settings(), NOW, search_available=False)
    assert rep.skipped_no_search > 0 and "niche_discovery" not in rep.planned


def test_empty_streak_backs_off_the_worker_and_a_finding_resets_it():
    svc = research(None, research_empty_streak_pause=2)
    assert svc.idle_factor() == 1
    with get_sessionmaker()() as s, s.begin():
        for i in range(4):
            s.execute(text("INSERT INTO research_tasks (id, kind, status, dedup_key, finished_at) VALUES "
                           "(gen_random_uuid(), 'brand_discovery', 'no_finding', :k, now() - make_interval(mins => :m))"),
                      {"k": f"e{i}", "m": i})
    assert svc.idle_factor() == 4
    with get_sessionmaker()() as s, s.begin():
        s.execute(text("INSERT INTO research_tasks (id, kind, status, dedup_key, finished_at) VALUES "
                       "(gen_random_uuid(), 'brand_discovery', 'succeeded', 'win', now() + interval '1 minute')"))
    assert svc.idle_factor() == 1


# ------------------------------------------------------------------------------- 3. cold-start niches
def test_a_single_genuine_creator_gets_label_only_niche_research():
    add_creator("solo@example.com", ["gaming"], keywords=["bgmi"], description="private description")
    with get_sessionmaker()() as s, s.begin():
        plan(s, research_settings(research_demand_min_count=3), NOW)
    rows = q("SELECT params, priority FROM research_tasks WHERE kind = 'niche_discovery'")
    assert rows == [({"category": "gaming", "label": "Gaming", "cold_start": True}, 45)]  # no counts, no keywords


def test_synthetic_accounts_are_excluded_from_demand_and_metrics(client):
    sid = add_creator("synthetic@example.com", ["parenting"])
    with get_sessionmaker()() as s, s.begin():
        s.execute(text("UPDATE users SET is_synthetic = true WHERE id = (SELECT user_id FROM creator_profiles "
                       "WHERE id = :c)"), {"c": sid})
        plan(s, research_settings(), NOW)
    assert q("SELECT count(*) FROM research_tasks WHERE kind = 'niche_discovery'")[0][0] == 0
    from app import admin_cli

    add_creator("real@example.com", ["parenting"])
    assert admin_cli.main(["mark-synthetic", "--email", "real@example.com"]) == 0
    assert q("SELECT action FROM admin_audit_log WHERE action LIKE 'account.%'") == [("account.mark_synthetic",)]
    assert admin_cli.main(["unmark-synthetic", "--email", "real@example.com"]) == 0
    assert q("SELECT count(*) FROM users WHERE is_synthetic")[0][0] == 1  # nothing deleted, explicit only


def test_aggregated_niches_use_only_keywords_shared_by_k_creators():
    for i in range(3):
        add_creator(f"g{i}@example.com", ["gaming"], keywords=["mobile esports", f"private-{i}"])
    with get_sessionmaker()() as s, s.begin():
        plan(s, research_settings(research_demand_min_count=3), NOW)
    params = q("SELECT params FROM research_tasks WHERE kind = 'niche_discovery'")[0][0]
    assert params["keywords"] == ["mobile esports"] and params["demand"]["creators"] == 3
    assert "cold_start" not in params


# ------------------------------------------------------------------------------- 5. provider gates
def test_gate_opens_after_provider_failures_and_half_opens_after_cooldown():
    clock = [0.0]
    g = providers.ProviderGate("x", threshold=2, base_cooldown=10, monotonic=lambda: clock[0])
    g.failure("timeout")
    assert g.allow() and g.state == "degraded"
    g.failure("timeout")
    assert not g.allow() and g.state == "open"
    clock[0] = 11
    assert g.allow() and g.state == "half_open"
    g.failure("timeout")  # trial failed: cooldown doubled
    clock[0] = 25
    assert not g.allow()
    clock[0] = 32
    g.success()
    assert g.allow() and g.state == "closed" and g.skipped == 2


def test_signals_llm_is_not_called_while_the_provider_is_unavailable():
    from app.signals.config import SignalSettings
    from app.signals.rules import BrandForms
    from app.signals.service import SignalCycleReport, SignalService

    class Down:
        model = "m"
        calls = 0

        def complete(self, request):
            Down.calls += 1
            raise LLMError("cannot reach Ollama (ConnectError)", transient=True)

    svc = SignalService(get_sessionmaker(), SignalSettings(database_url=os.environ["DATABASE_URL"],
                                                           signals_llm_provider="ollama"), llm=Down())
    forms = BrandForms("Zentrova", ("Zentrova",))
    rep = SignalCycleReport()
    for i in range(5):
        svc._llm_classify(forms, f"Zentrova news {i}", None, rep)
    assert Down.calls == 2 and providers.gate("ollama").state == "open"  # 2 failures, then no more calls
    assert svc._llm_classify(forms, "Zentrova news 9", None, rep) == {"status": "deferred",
                                                                     "error": "provider_unavailable"}


def test_startup_probe_failure_opens_the_gate_and_disabled_providers_are_never_called():
    def boom(url, timeout):
        raise httpx.ConnectError("refused")

    probe = providers.probe_ollama("http://ollama:11434", "qwen3:1.7b", get=boom)
    assert probe == {"status": "unreachable", "error": "ConnectError"}
    g = providers.register("ollama", configured=True, probe=probe)
    assert g.state == "open" and not g.allow()
    d = providers.register("search", configured=False)
    assert d.state == "disabled" and not d.allow()
    ok = providers.probe_ollama("http://o", "qwen3:1.7b",
                                get=lambda u, t: httpx.Response(200, json={"models": [{"name": "qwen3:1.7b"}]}))
    assert ok["status"] == "ok"


def test_embedding_outage_stops_repeated_calls_and_matching_degrades_to_missing_semantic(make_client):
    from app.embeddings.client import QueryEmbeddingUnavailable

    class Down:
        max_batch = 1
        calls = 0

        def embed_documents(self, texts):
            Down.calls += 1
            raise QueryEmbeddingUnavailable("embedding service unreachable")

    beauty_world()
    pid = _onboard(make_client(), "degraded@example.com")
    report = _drain(matcher(embedder=Down()))
    assert report.done == 1  # the request still completes: semantic recorded as missing, rules still apply
    assert Down.calls == 2 and providers.gate("embeddings").state == "open"  # then no more failing calls
    assert q("SELECT count(*) FROM creator_embeddings WHERE creator_profile_id = :c", c=pid)[0][0] == 0


def test_pipeline_health_endpoint_reports_providers_queue_and_fairness(make_client):
    from tests.test_admin import make_admin

    providers.configure(get_sessionmaker(), "test")
    providers.register("search", configured=True, probe={"status": "ok"})
    beauty_world()
    _onboard(make_client(), "health@example.com")
    _drain()
    admin = make_admin(make_client)
    body = admin.get("/admin/pipeline-health").json()
    assert any(p["provider"] == "search" and p["state"] == "closed" for p in body["providers"])
    assert body["matching_requests"]["done_24h"] == 1 and body["matching_requests"]["p50_s"] is not None
    assert "research_groups" in body


# ------------------------------------------------------------------------------- 6. rationale
def test_rationale_is_persisted_versioned_and_shown_in_lead_detail(make_client):
    beauty_world()
    c = make_client()
    pid = _onboard(c, "why@example.com")
    _drain()
    rat = q("SELECT score_breakdown->'rationale' FROM leads WHERE creator_id = :c AND status = 'active' LIMIT 1",
            c=pid)[0][0]
    assert rat["version"] == "r1" and rat["scoring_version"] == "m15.3" and rat["eligible"] is True
    assert rat["basis"] in ("niche_or_keyword", "semantic_relevance", "curated_industry_fit",
                            "corroborated_industry_fit")
    features = {x["feature"] for x in rat["supporting"]}
    assert {"semantic", "category"} <= features and rat["exclusions"] == []
    lead_id = q("SELECT id FROM leads WHERE creator_id = :c AND status = 'active' LIMIT 1", c=pid)[0][0]
    detail = c.get(f"/creators/me/leads/{lead_id}").json()
    assert detail["rationale"] == rat
    other = make_client()
    _onboard(other, "nosy@example.com")
    assert other.get(f"/creators/me/leads/{lead_id}").status_code == 404  # tenant isolation unchanged
    excluded = q("SELECT score_breakdown->'rationale'->'exclusions' FROM leads WHERE creator_id = :c AND "
                 "status <> 'active' LIMIT 1", c=pid)
    for (ex,) in excluded:
        assert all(set(x) == {"code", "label"} for x in ex)


# ------------------------------------------------------------------------------- 4. research agent path
AGENT_NOW = BASE_TIME + timedelta(days=1)  # the clock the research service and the test agent run on
ZEN_URL = "https://wire.example.com/2026/12/zentrova-snack-creators"
ZEN_TITLE = "Zentrova launches plant-based snack range with creator campaign"


class QuerySearch:
    """Answers only queries that name Zentrova: the deterministic workflow's generic query finds nothing."""
    name = "mock"

    def __init__(self):
        self.queries = []

    def search(self, query, k):
        self.queries.append(query)
        if "zentrova" not in query.lower():
            return []
        return [SearchResult(title=ZEN_TITLE, url=ZEN_URL, snippet="snack range", domain="wire.example.com")]


def _zen_page():
    body = ("Zentrova will work with food creators on Instagram for its plant-based snack range." + LONG)
    html = article_html(ZEN_TITLE, body, published=BASE_TIME)
    # the agent's fetch_webpage reads meta/time dates (not JSON-LD), like most real news pages provide
    return html.replace("<head>", f"<head><meta property='article:published_time' content='{BASE_TIME.isoformat()}'>", 1)


def _agent_builder(script_fn, search):
    from tests.agent_helpers import html_handler, make_agent

    handler = html_handler({ZEN_URL: (200, "text/html", _zen_page())})
    built = []

    def build(brief):
        agent, _ = make_agent(script_fn(), search=search, handler=handler)
        agent.task_brief = brief  # what build_agent_builder passes as task_brief= in the worker
        agent.objective = f"{agent.objective} Research task: {brief}"
        built.append(agent)
        return agent

    build.built = built
    return build


def _research_with_agent(search, builder):
    svc = research(search)
    svc.agent_builder = builder
    return svc


def test_agent_runs_after_no_finding_and_its_evidence_reaches_discovery_eligibility_and_matching():
    from app.brand_discovery.config import BrandDiscoverySettings
    from app.brand_discovery.service import BrandDiscoveryService
    from app.signals.config import SignalSettings
    from app.signals.service import SignalService
    from tests.matching_helpers import seed_niches
    from tests.processing_helpers import make_extractor, make_processor

    seed_niches()
    creator = add_creator("snacks@example.com", ["food"], keywords=["snack"], description="Healthy snack reviews")
    search = QuerySearch()
    script = lambda: [call("search_web", query="Zentrova snack creator campaign"),  # noqa: E731
                      call("fetch_webpage", url=ZEN_URL),
                      call("finish", outcome="no_finding", summary="page fetched; submitting nothing")]
    builder = _agent_builder(script, search)
    with get_sessionmaker()() as s, s.begin():
        planner_enqueue(s, Proposal("brand_discovery", "global:0", 30, {"query": "snack brand creator campaign"}),
                        origin="planner")
    out = _research_with_agent(search, builder).run_cycle(plan=False)
    assert out.outcomes == {"succeeded": 1}, q("SELECT result FROM research_tasks")
    res = q("SELECT result FROM research_tasks")[0][0]
    assert res["summary"].startswith("agent found 1") and res["agent"]["agent_status"] == "no_finding"
    assert res["agent"]["webpages_fetched"] == 1 and "zentrova" not in search.queries[0].lower()
    assert q("SELECT count(*) FROM agent_runs WHERE agent_type = 'research_task'")[0][0] == 1
    assert q("SELECT title FROM articles") == [(ZEN_TITLE,)]
    # the ingested article flows through the ordinary pipeline: unknown brand -> registered -> event -> lead
    make_processor(extractor=make_extractor({"ORG": ["Zentrova"], "PRODUCT": []})).run_cycle()
    BrandDiscoveryService(get_sessionmaker(), BrandDiscoverySettings(
        database_url=os.environ["DATABASE_URL"], brand_enrichment_llm_provider="off",
        brand_discovery_retry_backoff_seconds=0), llm=False).run_cycle()
    assert q("SELECT name, discovery_method FROM brands WHERE discovery_method = 'auto'") == [("Zentrova", "auto")]
    SignalService(get_sessionmaker(), SignalSettings(database_url=os.environ["DATABASE_URL"],
                                                     signals_llm_provider="off"), llm=False).run_cycle(now=AGENT_NOW)
    status = q("SELECT status, decision_reasons FROM events")
    assert status and status[0][0] == "accepted", (status, q("SELECT count(*) FROM article_brands"),
                                                   q("SELECT * FROM article_signals"))
    run = matcher().run(now=AGENT_NOW)
    leads = q("SELECT status, score_breakdown->'rationale'->>'basis' FROM leads WHERE creator_id = :c", c=creator)
    assert run.excluded_ineligible == 0 and run.leads_created == 1
    assert leads == [("active", "niche_or_keyword")]  # explained by the creator's own keyword found in the evidence


def test_agent_fabricated_ids_repeated_calls_and_invalid_output_store_nothing():
    search = QuerySearch()
    fake = str(uuid.uuid4())
    script = lambda: [call("search_web", query="Zentrova snack creator campaign"),  # noqa: E731
                      call("search_web", query="Zentrova snack creator campaign"),  # repeated: not executed again
                      call("submit_discovery_candidate", brand_id=fake, signal_type="influencer_campaign",
                           summary="fabricated", evidence_refs=["W9"]),
                      llm_text("not a tool call"), llm_text("still not"), llm_text("nope")]
    builder = _agent_builder(script, search)
    with get_sessionmaker()() as s, s.begin():
        planner_enqueue(s, Proposal("brand_discovery", "global:1", 30, {"query": "snack brand"}), origin="planner")
    out = _research_with_agent(search, builder).run_cycle(plan=False)
    assert out.outcomes == {"no_finding": 1}
    assert sum("zentrova" in x.lower() for x in search.queries) == 1  # the duplicate call never reached search
    steps = q("SELECT tool_name, status FROM agent_tool_calls ORDER BY sequence")
    assert ("search_web", "duplicate_call") in steps
    assert ("submit_discovery_candidate", "ok") not in steps
    assert q("SELECT count(*) FROM discovery_candidates")[0][0] == 0
    assert q("SELECT count(*) FROM articles")[0][0] == 0  # nothing was fetched, nothing ingested
    assert providers.gate("ollama").state == "closed"  # bad model output is not a provider failure


def test_agent_provider_failures_open_the_gate_and_later_tasks_skip_the_agent():
    from app.agents.llm.mock import MockProvider

    class Down(MockProvider):
        def complete(self, request):
            raise LLMError("model call timed out after 120s", transient=True)

    from tests.agent_helpers import html_handler, make_agent

    def build(brief):
        agent, _ = make_agent(Down([]), search=QuerySearch(), handler=html_handler())
        agent.task_brief = brief
        return agent

    with get_sessionmaker()() as s, s.begin():
        for i in range(3):
            planner_enqueue(s, Proposal("brand_discovery", f"global:{i}", 30, {"query": "snack brand"}),
                            origin="planner")
    out = _research_with_agent(QuerySearch(), build).run_cycle(plan=False)
    assert out.outcomes == {"no_finding": 3}
    agents = [r[0] for r in q("SELECT result->'agent' FROM research_tasks ORDER BY finished_at")]
    assert agents[0]["agent_termination"] == "model_error" and agents[1]["agent_termination"] == "model_error"
    assert agents[2] == "provider_unavailable"  # gate open after two provider failures: no doomed third run
    assert q("SELECT count(*) FROM agent_runs")[0][0] == 2


# ------------------------------------------------------------------------------- 9. kill -9 during a claimed task
def kill_pages() -> dict:
    from tests.kill_helpers import PAGES

    return {PAGES[0]: article_html("Kestrel Nine signs creators for festive campaign", "Kestrel Nine" + LONG),
            PAGES[1]: article_html("Kestrel Nine names creator ambassadors", "Kestrel Nine" + LONG)}


def kill_search():
    from app.agents.search.base import MockSearchProvider
    from tests.kill_helpers import PAGES
    from tests.test_phase15c import results

    return MockSearchProvider(results(*PAGES))


def _start_and_kill(mode: str) -> None:
    child = subprocess.Popen([sys.executable, "-m", "tests.kill_helpers", mode], stdout=subprocess.PIPE,
                             stderr=subprocess.PIPE, text=True, env=os.environ.copy())
    try:
        deadline = time.monotonic() + 90
        while time.monotonic() < deadline:
            line = child.stdout.readline()
            if "EFFECTS_COMMITTED" in line:
                break
            if not line and child.poll() is not None:
                raise AssertionError(f"child exited early: {child.stderr.read()[-2000:]}")
        else:
            raise AssertionError("child never reached the kill point")
        child.send_signal(signal.SIGKILL)  # no cleanup, no lease release: a crashed container
    finally:
        child.kill()  # no-op if already dead; never leave a child behind
        child.wait(timeout=30)
        child.stdout.close()
        child.stderr.close()
    assert child.returncode == -signal.SIGKILL


def _expire_leases(table: str) -> None:
    with get_sessionmaker()() as s, s.begin():  # stands in for waiting out the lease
        s.execute(text(f"UPDATE {table} SET lease_until = now() - interval '1 second' WHERE status = 'running'"))


def test_killed_matching_worker_is_recovered_without_duplicate_leads(make_client):
    beauty_world()
    pid = _onboard(make_client(), "killed@example.com")
    _start_and_kill("matching")
    assert q("SELECT status, attempts FROM creator_match_requests") == [("running", 1)]  # orphaned claim
    leads_before = q("SELECT event_id, status, score FROM leads WHERE creator_id = :c ORDER BY event_id", c=pid)
    assert leads_before  # the killed run had committed its leads
    assert _drain().claimed == 0  # lease still valid: nobody else takes it
    _expire_leases("creator_match_requests")
    report = _drain()
    assert (report.recovered, report.claimed, report.done) == (1, 1, 1)
    assert q("SELECT status, attempts FROM creator_match_requests") == [("done", 2)]
    assert q("SELECT event_id, status, score FROM leads WHERE creator_id = :c ORDER BY event_id", c=pid) == leads_before
    assert q("SELECT count(*), count(DISTINCT event_id) FROM leads WHERE creator_id = :c", c=pid)[0] == \
        (len(leads_before), len(leads_before))
    assert q("SELECT count(*) FROM notifications")[0][0] == 0  # no duplicate side effects (matching sends none)


def test_killed_research_worker_is_recovered_and_resumes_without_duplicate_articles():
    with get_sessionmaker()() as s, s.begin():
        planner_enqueue(s, Proposal("brand_discovery", "global:kill", 30, {"query": "creator campaign"}),
                        origin="planner")
    _start_and_kill("research")
    assert q("SELECT status, attempts FROM research_tasks") == [("running", 1)]
    assert q("SELECT count(*) FROM articles")[0][0] == 1  # first page committed before the crash
    svc = research(kill_search(), handler=lambda r: httpx.Response(
        200, text=kill_pages().get(str(r.url), ""), headers={"content-type": "text/html"}),
        research_fetches_per_task=4)
    assert svc.claim() is None  # leased
    _expire_leases("research_tasks")
    assert svc.recover() == 1
    task = svc.claim()
    assert svc.run_task(task) == "succeeded"
    res = q("SELECT status, attempts, result->'stats'->>'already_known', result->'stats'->>'ingested' "
            "FROM research_tasks")
    assert q("SELECT count(*), count(DISTINCT normalized_url) FROM articles")[0] == (2, 2)
    assert res[0][:2] == ("succeeded", 2), res
