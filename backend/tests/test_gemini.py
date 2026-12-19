"""Phase 15E: hosted Gemini provider with mocked HTTP only (httpx.MockTransport; no network, no key).
Covers request mapping (function calling, thought signatures, JSON schema), response parsing, error mapping
(rate limits, daily quota, billing/permission, 5xx, timeouts, malformed tool calls, safety blocks), the outbound
privacy check, daily/purpose limits with usage + latency accounting, and the agent / signals / enrichment paths."""

from __future__ import annotations

import json
import os
from datetime import timedelta

import httpx
import pytest
from pydantic import ValidationError
from sqlalchemy import text

from app.agents.llm import LLMError, LLMMessage, LLMRequest, OutboundRefused, QuotaExhausted, ToolCall, ToolSpec
from app.agents.llm.factory import GeminiSettings, build_gemini, gate_name
from app.agents.llm.gemini import GeminiProvider, OutboundGuard
from app.agents.llm.usage import Limits, MeteredProvider, parse_purpose_caps, usage_today
from app.agents.orchestrator import DiscoveryAgent
from app.agents.search import DisabledSearchProvider
from app.db import get_engine, get_sessionmaker
from app.models import AgentToolCall
from tests.agent_helpers import BRAND, EMB_MODEL, EMB_REV, agent_settings, candidate_args, launch_fixture

FAKE_KEY = "test-gemini-key-not-real-0123456789"


class Recorder:
    """Scripted Gemini endpoint: each item is a dict (200 JSON body), an (status, body) tuple, or an exception."""

    def __init__(self, script):
        self.script = list(script)
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if not self.script:
            raise AssertionError("unexpected extra Gemini request")
        item = self.script.pop(0)
        if isinstance(item, Exception):
            raise item
        status, body = item if isinstance(item, tuple) else (200, item)
        return httpx.Response(status, json=body)

    def body(self, i: int = -1) -> dict:
        return json.loads(self.requests[i].content)


def provider(script, *, guard=None, **kw) -> tuple[GeminiProvider, Recorder]:
    rec = Recorder(script)
    client = httpx.Client(transport=httpx.MockTransport(rec))
    return GeminiProvider(FAKE_KEY, "gemini-test-flash", client=client, guard=guard or OutboundGuard([FAKE_KEY]),
                          **kw), rec


def fc(name, args, *, sig=None, call_id=None, usage=(100, 20, 5)):
    part = {"functionCall": {"name": name, "args": args, **({"id": call_id} if call_id else {})}}
    if sig:
        part["thoughtSignature"] = sig
    return {"candidates": [{"content": {"role": "model", "parts": [part]}, "finishReason": "STOP"}],
            "usageMetadata": {"promptTokenCount": usage[0], "candidatesTokenCount": usage[1],
                              "thoughtsTokenCount": usage[2], "totalTokenCount": sum(usage)}}


def txt(content, finish="STOP"):
    return {"candidates": [{"content": {"role": "model", "parts": [{"text": content}]}, "finishReason": finish}],
            "usageMetadata": {"promptTokenCount": 50, "candidatesTokenCount": 10, "totalTokenCount": 60}}


REQ = LLMRequest(system="You research public brand news.", messages=(LLMMessage("user", "Find one lead."),),
                 tools=(ToolSpec("finish", "End the run.", {"type": "object", "properties": {
                     "summary": {"type": "string"}}, "required": ["summary"], "additionalProperties": False}),),
                 max_output_tokens=300, timeout_seconds=30)


# ---------------------------------------------------------------- request / response mapping

def test_request_maps_tools_history_and_keeps_key_out_of_url():
    p, rec = provider([fc("finish", {"summary": "done"}, sig="c2lnLTE=", call_id="call-1"), txt("ok")])
    r1 = p.complete(REQ)
    assert r1.tool_calls[0].name == "finish" and r1.tool_calls[0].arguments == {"summary": "done"}
    assert r1.usage.input_tokens == 100 and r1.usage.output_tokens == 25  # thinking tokens count as output
    sent = rec.requests[0]
    assert sent.headers["x-goog-api-key"] == FAKE_KEY and FAKE_KEY not in str(sent.url)
    assert str(sent.url).endswith("/v1beta/models/gemini-test-flash:generateContent")
    body = rec.body(0)
    assert body["systemInstruction"] == {"parts": [{"text": "You research public brand news."}]}
    decl = body["tools"][0]["functionDeclarations"][0]
    assert decl["name"] == "finish" and decl["parametersJsonSchema"]["required"] == ["summary"]
    assert body["generationConfig"]["maxOutputTokens"] == 300
    # second turn: the call (with its thought signature and id) and its result go back unchanged
    history = REQ.messages + (LLMMessage("assistant", "", tool_calls=r1.tool_calls),
                              LLMMessage("tool", json.dumps({"ok": True}), tool_name="finish"))
    p.complete(LLMRequest(system=REQ.system, messages=history, tools=REQ.tools))
    contents = rec.body(1)["contents"]
    assert contents[1] == {"role": "model", "parts": [{"functionCall": {"name": "finish", "args": {"summary": "done"},
                                                                        "id": "call-1"},
                                                       "thoughtSignature": "c2lnLTE="}]}
    assert contents[2] == {"role": "user", "parts": [{"functionResponse": {"name": "finish", "response": {"ok": True},
                                                                           "id": "call-1"}}]}


def test_structured_output_thinking_and_thought_parts_are_ignored():
    p, rec = provider([{"candidates": [{"content": {"parts": [{"text": "secret reasoning", "thought": True},
                                                              {"text": '{"industry": "beauty"}'}]},
                                        "finishReason": "STOP"}]}], thinking_level="minimal", min_output_tokens=512)
    schema = {"type": "object", "properties": {"industry": {"type": "string"}}}
    r = p.complete(LLMRequest(system="s", messages=(LLMMessage("user", "x"),), response_schema=schema,
                              max_output_tokens=100))
    assert r.content == '{"industry": "beauty"}' and r.usage.input_tokens is None
    gen = rec.body()["generationConfig"]
    assert gen["responseMimeType"] == "application/json" and gen["responseJsonSchema"] == schema
    assert gen["thinkingConfig"] == {"thinkingLevel": "MINIMAL"} and gen["maxOutputTokens"] == 512


@pytest.mark.parametrize("finish", ["MALFORMED_FUNCTION_CALL", "UNEXPECTED_TOOL_CALL", "TOO_MANY_TOOL_CALLS"])
def test_malformed_tool_calls_become_invalid_outputs_not_failures(finish):
    body = fc("finish", {"summary": "x"})
    body["candidates"][0]["finishReason"] = finish
    p, _ = provider([body])
    r = p.complete(REQ)
    assert r.tool_calls == () and r.finish_reason == finish


def test_string_arguments_are_parsed_and_garbage_is_passed_on_unvalidated():
    p, _ = provider([fc("finish", '{"summary": "a"}'), fc("finish", "not json")])
    assert p.complete(REQ).tool_calls[0].arguments == {"summary": "a"}
    assert p.complete(REQ).tool_calls[0].arguments == "not json"  # the tool registry rejects it


@pytest.mark.parametrize(("status", "body", "kind", "transient"), [
    (429, {"error": {"code": 429, "status": "RESOURCE_EXHAUSTED", "message": "Quota exceeded: requests per minute"}},
     LLMError, False),
    (429, {"error": {"code": 429, "status": "RESOURCE_EXHAUSTED",
                     "message": "Quota exceeded for metric: generate_content_free_tier_requests, limit per day"}},
     QuotaExhausted, False),
    (403, {"error": {"status": "PERMISSION_DENIED", "message": "FREE_TIER_VERIFICATION_REQUIRED"}}, LLMError, False),
    (402, {"error": {"code": "payment_required", "message": "billing"}}, LLMError, False),
    (401, {"error": {"status": "UNAUTHENTICATED"}}, LLMError, False),
    (404, {"error": {"status": "NOT_FOUND"}}, LLMError, False),
    (400, {"error": {"status": "INVALID_ARGUMENT"}}, LLMError, False),
    (500, {"error": {"status": "INTERNAL"}}, LLMError, True),
    (503, {"error": {"status": "UNAVAILABLE"}}, LLMError, True),
])
def test_http_errors_are_mapped_and_never_leak_the_key(status, body, kind, transient):
    p, _ = provider([(status, body)])
    with pytest.raises(LLMError) as info:
        p.complete(REQ)
    assert type(info.value) is kind and info.value.transient is transient
    assert FAKE_KEY not in info.value.message
    if status in (402, 403):
        assert "unavailable" in info.value.message  # never an upgrade path


def test_timeouts_transport_errors_and_blocks():
    p, _ = provider([httpx.ReadTimeout("slow"), httpx.ConnectError("down"),
                     {"promptFeedback": {"blockReason": "SAFETY"}},
                     {"candidates": [{"content": {"parts": []}, "finishReason": "SAFETY"}]}])
    for transient in (True, True, False, False):
        with pytest.raises(LLMError) as info:
            p.complete(REQ)
        assert info.value.transient is transient


def test_probe_reports_model_availability_without_generation():
    calls = []

    def get(url, headers, timeout):
        calls.append(url)
        return httpx.Response(200, json={"name": "models/gemini-test-flash", "inputTokenLimit": 1000,
                                         "supportedGenerationMethods": ["generateContent"], "thinking": True})
    p, rec = provider([])
    assert p.probe(get=get)["status"] == "ok" and calls[0].endswith("/models/gemini-test-flash")
    assert p.probe(get=lambda *a, **k: httpx.Response(404))["status"] == "model_missing"
    assert not rec.requests


# ---------------------------------------------------------------- privacy

def test_outbound_guard_redacts_emails_and_refuses_secrets_before_sending(monkeypatch):
    p, rec = provider([txt("ok")])
    p.complete(LLMRequest(system="s", messages=(LLMMessage("user", "Contact press@lumora.example.com today"),)))
    assert "press@lumora" not in rec.requests[0].content.decode()
    leak = LLMRequest(system="s", messages=(LLMMessage("user", f"key is {FAKE_KEY}"),))
    with pytest.raises(OutboundRefused):
        p.complete(leak)
    assert len(rec.requests) == 1  # nothing sent
    monkeypatch.setenv("SOME_SERVICE_TOKEN", "env-secret-value-123456")
    with pytest.raises(OutboundRefused):  # default guard reads secret-named environment variables
        OutboundGuard().clean("prefix env-secret-value-123456 suffix")


def test_public_only_creator_demand_exposes_labels_only():
    from app.agents.tools import GetCreatorDemandIn, ToolContext, get_creator_demand

    launch_fixture()
    ctx = ToolContext(get_sessionmaker(), agent_settings(agent_public_only=True), None, None, None, EMB_MODEL,
                      EMB_REV)
    out = get_creator_demand(ctx, GetCreatorDemandIn(reason="x"))
    assert out.result["categories"] and all(set(c) == {"label"} for c in out.result["categories"])
    assert "creators_onboarded" not in out.result


def test_pitch_generation_cannot_select_a_hosted_provider():
    from app.config import Settings

    with pytest.raises(ValidationError):
        Settings(database_url=os.environ["DATABASE_URL"], pitch_llm_provider="gemini")


# ---------------------------------------------------------------- settings / metering

def test_settings_models_and_caps():
    st = GeminiSettings(gemini_api_key=FAKE_KEY, gemini_model="gemini-a", signals_gemini_model="gemini-b")
    assert st.model_for("signals") == "gemini-b" and st.model_for("research_agent") == "gemini-a"
    assert FAKE_KEY not in repr(st) and FAKE_KEY not in str(st.model_dump())
    with pytest.raises(ValidationError):
        GeminiSettings(gemini_model="models/../x")
    with pytest.raises(ValidationError):
        GeminiSettings(gemini_base_url="http://example.com")
    with pytest.raises(ValueError):
        parse_purpose_caps("pitches:10")
    with pytest.raises(LLMError):  # missing key: unavailable, not a call
        build_gemini("signals", sessions=get_sessionmaker(), settings=GeminiSettings(gemini_model="gemini-a"))


def test_signal_classification_version_tracks_the_hosted_model(monkeypatch):
    from app.agents.llm import factory
    from app.signals.config import SignalSettings

    base = dict(database_url=os.environ["DATABASE_URL"])
    monkeypatch.setenv("GEMINI_MODEL", "gemini-a")
    factory.get_gemini_settings.cache_clear()
    v1 = SignalSettings(**base, signals_llm_provider="gemini").classification_version
    monkeypatch.setenv("GEMINI_MODEL", "gemini-b")
    factory.get_gemini_settings.cache_clear()
    v2 = SignalSettings(**base, signals_llm_provider="gemini").classification_version
    factory.get_gemini_settings.cache_clear()
    assert v1 != v2 != SignalSettings(**base, signals_llm_provider="ollama").classification_version


def metered(script, *, purpose="signals", requests=10, tokens=10_000, caps=None):
    inner, rec = provider(script)
    ticks = iter(range(0, 10_000, 250))
    return MeteredProvider(inner, get_sessionmaker(), purpose, Limits(requests, tokens, caps or {}),
                           monotonic=lambda: next(ticks) / 1000), rec


def test_daily_limits_refuse_before_sending_and_usage_is_recorded():
    m, rec = metered([txt("a"), (500, {}), txt("b")], requests=3)
    m.complete(REQ)
    with pytest.raises(LLMError):
        m.complete(REQ)
    m.complete(REQ)
    with pytest.raises(QuotaExhausted):
        m.complete(REQ)
    assert len(rec.requests) == 3  # the 4th was refused locally
    with get_engine().connect() as conn:
        rows = usage_today(type("S", (), {"execute": conn.execute})())
    assert len(rows) == 1
    row = rows[0]
    assert (row["provider"], row["purpose"], row["requests"], row["failures"], row["quota_refusals"]) == (
        "gemini", "signals", 3, 1, 1)
    assert row["input_tokens"] == 100 and row["output_tokens"] == 20 and row["avg_ms"] == 250
    assert m.remaining()["requests"] == 0


def test_token_and_purpose_limits_are_shared_across_purposes():
    a, _ = metered([txt("a")], purpose="signals", tokens=60, caps={"enrichment": 1})
    a.complete(REQ)  # 60 tokens used
    b, rec_b = metered([], purpose="enrichment", tokens=60, caps={"enrichment": 1})
    with pytest.raises(QuotaExhausted) as info:
        b.complete(REQ)
    assert "tokens" in info.value.message and not rec_b.requests
    c, rec_c = metered([txt("x"), txt("y")], purpose="enrichment", caps={"enrichment": 1})
    c.complete(REQ)
    with pytest.raises(QuotaExhausted) as info:
        c.complete(REQ)
    assert "enrichment requests" in info.value.message and len(rec_c.requests) == 1


def test_gate_names_follow_the_provider():
    p, _ = provider([])
    assert gate_name(p) == "gemini" and gate_name(None) == "ollama"


# ---------------------------------------------------------------- agent integration (mocked Gemini)

def run_agent(script, **settings):
    fx = launch_fixture()
    script = [s(fx) if callable(s) else s for s in script]
    m, rec = metered(script, purpose="research_agent", **settings.pop("limits", {}))
    agent = DiscoveryAgent(get_sessionmaker(), agent_settings(llm_provider="gemini", agent_public_only=True,
                                                              **settings), m, DisabledSearchProvider(),
                           embedding_model=EMB_MODEL, embedding_revision=EMB_REV)
    return agent.run(), rec, fx


def steps(run_id):
    with get_sessionmaker()() as s:
        return [(r.tool_name, r.status) for r in s.query(AgentToolCall).filter_by(agent_run_id=run_id)
                .order_by(AgentToolCall.sequence)]


def test_agent_on_gemini_rejects_invalid_tool_calls_and_validates_evidence():
    bad = fc("finish", {"summary": "x"})
    bad["candidates"][0]["finishReason"] = "MALFORMED_FUNCTION_CALL"
    report, rec, fx = run_agent([
        fc("delete_everything", {"table": "users"}, sig="s1"),          # unknown tool
        fc("search_articles", {"query": 42, "bogus": True}),             # schema-invalid arguments
        bad,                                                              # malformed call -> invalid output
        fc("search_articles", {"query": "beauty creators campaign", "limit": 5}),
        fc("search_brands", {"query": BRAND}),
        lambda fx: fc("submit_discovery_candidate", {"candidate": candidate_args(fx["brand_id"])}),
    ])
    assert report.status == "completed" and report.termination_reason == "candidate_submitted"
    names = steps(report.run_id)
    assert ("delete_everything", "rejected") in names and ("search_articles", "rejected") in names
    assert names[-1] == ("submit_discovery_candidate", "ok")
    # the thought signature of the first call was returned on the next request
    assert any(p.get("thoughtSignature") == "s1" for c in rec.body(1)["contents"] for p in c["parts"])
    sent = b"".join(r.content for r in rec.requests).decode()
    assert "creators_onboarded" not in sent  # public-only tools


def test_agent_stops_when_the_quota_is_exhausted():
    report, rec, _ = run_agent([fc("search_articles", {"query": "beauty", "limit": 3}),
                                fc("search_articles", {"query": "beauty", "limit": 3})],
                               limits={"requests": 2})
    assert report.status == "failed" and report.termination_reason == "quota_exhausted"
    assert len(rec.requests) == 2


def test_agent_fails_cleanly_on_provider_errors_after_one_retry():
    report, rec, _ = run_agent([(503, {}), (503, {})])
    assert report.status == "failed" and report.termination_reason == "model_error" and len(rec.requests) == 2


# ---------------------------------------------------------------- signals / enrichment on Gemini

def test_signals_defer_on_quota_without_using_attempts_then_classify():
    from tests.test_signals import NOW, brand, process, q, settings
    from app.signals.service import SignalService

    brand("Zentrova")
    process(("Zentrova marketing chief talks consumer trust",
             "She said Zentrova will rely more on creators this summer."))
    exhausted, rec = metered([], requests=0)
    r1 = SignalService(get_sessionmaker(), settings(signals_llm_provider="gemini"), llm=exhausted).run_cycle(now=NOW)
    assert r1.llm_calls == 0 and r1.llm_failures == 0 and not rec.requests
    assert q("SELECT needs_classification FROM article_signals")[0][0] is True
    ok, _ = metered([txt('{"signal_type": "influencer_campaign", "brand_role": "primary", "evidence_quote": '
                         '"She said Zentrova will rely more on creators this summer.", "explicit_open_call": false}')])
    r2 = SignalService(get_sessionmaker(), settings(signals_llm_provider="gemini"), llm=ok).run_cycle(
        now=NOW + timedelta(hours=1))
    assert r2.llm_calls == 1 and r2.events_created == 1
    assert q("SELECT method FROM article_signals") == [("llm",)]


def test_signals_rate_limit_opens_the_gemini_gate_only():
    from app import providers
    from tests.test_signals import NOW, brand, process, settings
    from app.signals.service import SignalService

    brand("Zentrova")
    process(("Zentrova marketing chief talks consumer trust",
             "She said Zentrova will rely more on creators this summer."))
    limited, _ = metered([(429, {"error": {"status": "RESOURCE_EXHAUSTED", "message": "per minute"}})] * 2)
    SignalService(get_sessionmaker(), settings(signals_llm_provider="gemini"), llm=limited).run_cycle(now=NOW)
    assert providers.gate("ollama").state == "closed" and providers.gate("gemini").failures >= 1
    with get_engine().connect() as conn:
        assert conn.execute(text("SELECT sum(rate_limited) FROM llm_usage")).scalar() >= 1


def test_enrichment_defers_on_quota_then_uses_gemini():
    from tests.test_brand_discovery import process, q, service

    process(("Kestrel Nine signs creator collective", None))
    exhausted, rec = metered([], purpose="enrichment", requests=0)
    r1 = service(settings={"brand_enrichment_llm_provider": "gemini"}, llm=exhausted).run_cycle()
    assert r1.registered == ["Kestrel Nine"] and r1.llm_failures == 0 and not rec.requests
    assert q("SELECT enriched_at IS NULL, features ? 'enrichment_attempts' FROM brand_candidates "
             "WHERE status = 'registered'") == [(True, False)]  # deferred: no attempt used
    ok, rec2 = metered([txt('{"industry": "travel_hospitality"}')], purpose="enrichment")
    service(settings={"brand_enrichment_llm_provider": "gemini"}, llm=ok).run_cycle()
    assert ("industry", "travel_hospitality", "llm") in q("SELECT attribute, value, method FROM brand_enrichments")
    assert "Kestrel Nine" in rec2.requests[0].content.decode()


def test_pipeline_health_reports_usage_without_content(make_client):
    from tests.test_admin import make_admin

    m, _ = metered([txt("a")])
    m.complete(REQ)
    body = make_admin(make_client).get("/admin/pipeline-health").json()
    usage = body["llm_usage_today"]
    assert usage["rows"][0]["requests"] == 1 and usage["rows"][0]["purpose"] == "signals"
    assert usage["limits"]["daily_requests"] >= 0 and "Find one lead" not in json.dumps(body)


def test_tool_schemas_keep_fields_named_title_and_every_required_field_exists():
    from app.agents.tools import tool_specs

    def check(node):
        if isinstance(node, dict):
            for name in node.get("required", []):
                assert name in node.get("properties", {}), name
            assert "title" not in node or isinstance(node.get("title"), dict)  # only a property named title
            for v in node.values():
                check(v)
        elif isinstance(node, list):
            for v in node:
                check(v)

    specs = {t.name: t.parameters for t in tool_specs()}
    for schema in specs.values():
        check(schema)
    assert "title" in specs["submit_discovery_candidate"]["properties"]["candidate"]["properties"]
