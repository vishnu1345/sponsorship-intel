"""Phase 9 worked verification on SYNTHETIC data in the _test database (never the real dev data):
Beauty creator top 3 with breakdowns; an irrelevant strong-signal brand is not high priority; an unreviewed
discovery candidate never appears; a labelled notification fixture keeps the score and visibility but blocks
notification; reruns create no duplicates; creator A cannot read creator B's leads.

Runs with the hashing test embedder by default (CI). With RUN_MODEL_TESTS=1 (article-processor image, cached
weights) it uses the real multilingual model and writes $MATCHING_WORKED_OUT (default /tmp/matching_worked.json)."""

from __future__ import annotations

import json
import os
from datetime import UTC, datetime, timedelta

from sqlalchemy import text

from app.db import get_sessionmaker
from app.embeddings.client import LocalDocumentEmbedder
from app.matching.notifications import is_notification_eligible
from app.matching.service import MatchingService
from app.models import Lead
from tests.conftest import csrf_headers, register_and_login
from tests.matching_helpers import NOW, add_candidate, beauty_world, days_ago, leads_of
from tests.processing_helpers import HashingEmbeddingProvider, activate_version_id


def _provider():
    if os.environ.get("RUN_MODEL_TESTS") == "1":
        os.environ["HF_HUB_OFFLINE"] = "1"
        from app.embeddings.versions import MULTILINGUAL
        from app.processing.embeddings import SentenceTransformerProvider

        activate_version_id(2)
        return SentenceTransformerProvider(*MULTILINGUAL)
    return HashingEmbeddingProvider(max_input_tokens=256)


def test_worked_verification(make_client, monkeypatch):
    provider = _provider()
    import tests.matching_helpers as mh
    monkeypatch.setattr(mh, "HashingEmbeddingProvider", lambda **kw: provider)  # registry embeddings, same model
    w = beauty_world()
    unreviewed = add_candidate(w["brands"]["glowleaf"], "Glowleaf ambassador programme (unreviewed)",
                               "Unreviewed agent finding about creator ambassadors.", signal="public_creator_recruitment",
                               evidence=[{"url": "https://fixtures.example.com/unreviewed", "published": days_ago(1)}])
    svc = MatchingService(get_sessionmaker(), LocalDocumentEmbedder(provider))
    first = svc.run(now=NOW)
    rows = leads_of(w["creator"])
    out = {"model": f"{provider.model_name}@{provider.model_revision[:12]}", "run": first.counts(), "top3": []}
    for r in rows[:3]:
        b = r["score_breakdown"]
        out["top3"].append({"event": r["event_name"], "score": float(r["score"]), "tier": r["tier"],
                            "intent": b["intent"], "compatibility": b["compatibility"], "freshness": b["freshness"],
                            "contributions": b["contributions"], "final": b["final"],
                            "explanations": [e["text"] for e in b["explanations"]]})
    # 1. irrelevant strong-signal brand (finance recruitment, intent 100) is not high priority for a beauty creator
    ex = svc.run(now=NOW, persist=False, exhaustive=True)
    led = [e for e in ex.evaluations[w["creator"]] if e.event_id == w["events"]["ledgerly_recruit"]]
    with get_sessionmaker()() as s:
        from app.matching.facts import load_creator_facts
        ctx = svc.event_context(NOW)
        cf = load_creator_facts(s, [w["creator"]])[w["creator"]]
        from app.embeddings.versions import get_active
        evs, _ = svc.score_creator(s, cf, get_active(s), ctx, NOW, [], exhaustive=True)
    led_eval = next(e for e in evs if e.event_id == w["events"]["ledgerly_recruit"])
    out["irrelevant_strong_signal"] = {"intent": led_eval.intent.score, "compatibility": led_eval.compatibility.score,
                                       "score": led_eval.score, "tier": led_eval.tier, "eligible": led_eval.eligible,
                                       "reasons": led_eval.reasons}
    assert not led and not led_eval.eligible and "below_min_compatibility" in led_eval.reasons
    assert led_eval.tier == "low"
    assert all(r["event_id"] != w["events"]["ledgerly_recruit"] for r in rows)
    # 2. the unreviewed candidate is not an event and not a lead
    with get_sessionmaker()() as s:
        assert s.execute(text("SELECT event_id FROM discovery_candidates WHERE id = :c"), {"c": unreviewed}).scalar() is None
        assert s.execute(text("SELECT count(*) FROM events WHERE origin = 'discovery_candidate'")).scalar() == 0
    out["unreviewed_candidate_hidden"] = True
    # 3. labelled notification fixture
    top = rows[0]
    with get_sessionmaker()() as s, s.begin():  # LABELLED TEST FIXTURE: simulates a future delivery
        s.execute(text("UPDATE leads SET last_notified_at = :t WHERE id = :i"), {"t": NOW, "i": top["id"]})
    second = svc.run(now=NOW + timedelta(hours=1))
    with get_sessionmaker()() as s:
        lead = s.get(Lead, top["id"])
        out["notified_fixture"] = {"score_before": float(top["score"]), "score_after": float(lead.score),
                                   "status": lead.status,
                                   "notification_eligible": is_notification_eligible(lead, NOW + timedelta(hours=1))}
        assert lead.status == "active" and not out["notified_fixture"]["notification_eligible"]
        assert abs(float(lead.score) - float(top["score"])) < 1  # only freshness moved (1 hour)
    # 4. idempotent: no duplicates
    with get_sessionmaker()() as s:
        n, d = s.execute(text("SELECT count(*), count(DISTINCT (creator_id, event_id)) FROM leads")).one()
    out["reruns"] = {"second_run": second.counts(), "leads": n, "distinct_creator_event": d}
    assert n == d and second.leads_created == 0
    # 5. tenant isolation through the API
    a, b = make_client(), make_client()
    for c, email in ((a, "alice@example.com"), (b, "bob@example.com")):
        register_and_login(c, email)
        c.post("/users/profile", headers=csrf_headers(c), json={
            "display_name": email[:5], "categories": ["beauty"], "audience_size": 1000, "ig_handle": email[:5],
            "accept_terms": True, "terms_version": __import__("app.legal", fromlist=["x"]).CURRENT_TERMS_VERSION})
    svc.run(now=datetime.now(UTC))
    la = a.get("/creators/me/leads").json()["items"]
    assert la, "creator A has leads"
    out["tenant_isolation"] = {"a_leads": len(la), "b_reads_a_lead": b.get(f"/creators/me/leads/{la[0]['id']}").status_code}
    assert out["tenant_isolation"]["b_reads_a_lead"] == 404
    print(json.dumps(out, indent=1, default=str))
    if os.environ.get("RUN_MODEL_TESTS") == "1":
        with open(os.environ.get("MATCHING_WORKED_OUT", "/tmp/matching_worked.json"), "w") as fh:  # noqa: S108
            json.dump(out, fh, indent=1, default=str)
