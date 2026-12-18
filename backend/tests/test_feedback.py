"""Creator feedback and outcomes (Phase 13): creation, retrieval, updates, history, snapshots, duplicates, validation,
privacy of notes, tenant isolation, and compatibility with the CRM and the matching worker. SYNTHETIC data only."""

from __future__ import annotations

import threading
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from app import feedback
from app.db import get_sessionmaker
from tests.conftest import csrf_headers
from tests.digest_helpers import q
from tests.matching_helpers import matcher
from tests.test_leads_api import world_with_api_creators


def x(sql, **params):
    with get_sessionmaker()() as s:
        s.execute(text(sql), params)
        s.commit()


def world(make_client):
    w, a, b, *_ = world_with_api_creators(make_client)
    return w, a, b, a.get("/creators/me/leads").json()["items"][0]["id"]


def put(c, lead, kind, **body):
    return c.put(f"/creators/me/leads/{lead}/feedback/{kind}", headers=csrf_headers(c), json=body)


def fb(c, lead):
    return c.get(f"/creators/me/leads/{lead}/feedback").json()


def rows(kind=None):
    return q("SELECT kind, value, reason_codes, note, source, score_snapshot IS NOT NULL FROM lead_feedback "
             "WHERE kind = COALESCE(:k, kind) AND kind <> 'action' ORDER BY created_at, id", k=kind)


def test_empty_state_options_and_auth(make_client, client):
    w, a, b, lead = world(make_client)
    d = fb(a, lead)
    assert d["relevance"] is None and d["outcome"] is None and d["history"] == []
    assert [o["value"] for o in d["options"]["relevance"]] == ["relevant", "not_relevant", "unsure"]
    assert [o["value"] for o in d["options"]["outcomes"]] == ["not_pursued", "awaiting_response", "no_response", "brand_declined",
                                                              "positive_response", "deal_secured", "other"]
    assert len(d["options"]["reasons"]) == 7 and "private" in d["privacy_note"]
    assert client.get(f"/creators/me/leads/{lead}/feedback").status_code == 401
    assert client.put(f"/creators/me/leads/{lead}/feedback/outcome", json={"value": "other"}).status_code == 401
    assert a.put(f"/creators/me/leads/{lead}/feedback/outcome", json={"value": "other"}).status_code == 403  # CSRF


def test_relevance_create_update_clear_with_history_and_snapshot(make_client):
    w, a, b, lead = world(make_client)
    r = put(a, lead, "relevance", value="not_relevant", reasons=["audience_mismatch", "niche_mismatch"], note="  too young  ")
    d = r.json()
    assert r.status_code == 200 and d["recorded"] is True
    assert d["relevance"]["value"] == "not_relevant" and d["relevance"]["reasons"] == ["niche_mismatch", "audience_mismatch"]
    assert d["relevance"]["note"] == "too young" and d["relevance"]["source"] == "creator_reported"
    assert "not verified" in d["relevance"]["source_label"]
    assert a.get(f"/creators/me/leads/{lead}").json()["relevance_feedback"] == "not_relevant"  # legacy field in sync
    d = put(a, lead, "relevance", value="unsure").json()
    assert d["relevance"]["value"] == "unsure" and d["relevance"]["reasons"] == [] and len(d["history"]) == 2
    assert put(a, lead, "relevance", value="relevant").json()["relevance"]["value"] == "relevant"
    cleared = put(a, lead, "relevance", value=None).json()
    assert cleared["relevance"] is None and [h["value"] for h in cleared["history"]] == [None, "relevant", "unsure", "not_relevant"]
    assert [r[1] for r in rows("relevance")] == ["not_relevant", "unsure", "relevant", None]
    snap = q("SELECT score_snapshot FROM lead_feedback WHERE value = 'not_relevant'")[0][0]
    live = q("SELECT score, tier, scoring_version, score_breakdown FROM leads WHERE id = :l", l=lead)[0]
    assert snap["score"] == float(live[0]) and snap["tier"] == live[1] and snap["scoring_version"] == live[2]
    assert snap["score_breakdown"] == live[3] and snap["crm_stage"] == "new" and snap["lead_status"] == "active"


def test_outcomes_all_values_and_creator_disinterest_vs_brand_rejection(make_client):
    w, a, b, lead = world(make_client)
    for v in ("not_pursued", "awaiting_response", "no_response", "brand_declined", "positive_response", "deal_secured", "other"):
        d = put(a, lead, "outcome", value=v).json()
        assert d["outcome"]["value"] == v and d["outcome"]["source"] == "creator_reported"
    labels = {o["value"]: o["label"] for o in d["options"]["outcomes"]}
    assert "decided not to pursue" in labels["not_pursued"] and "brand declined" in labels["brand_declined"]
    assert q("SELECT outcome FROM leads WHERE id = :l", l=lead)[0][0] == "other"
    assert len(rows("outcome")) == 7
    d = put(a, lead, "outcome", value="brand_declined", reasons=["budget_mismatch"], note="They said budget is closed").json()
    assert d["outcome"]["reasons"] == ["budget_mismatch"] and d["outcome"]["note"].startswith("They said")


def test_duplicate_and_double_submit_record_one_row(make_client):
    w, a, b, lead = world(make_client)
    first = put(a, lead, "outcome", value="no_response", note="n")
    again = put(a, lead, "outcome", value="no_response", note="n")
    assert first.json()["recorded"] is True and again.json()["recorded"] is False
    assert len(rows("outcome")) == 1
    a2 = make_client(); from tests.conftest import login; login(a2, "alice@example.com")
    res, barrier = [], threading.Barrier(2)

    def go(c):
        barrier.wait(); res.append(put(c, lead, "relevance", value="relevant", reasons=[], note="same").json()["recorded"])

    ts = [threading.Thread(target=go, args=(c,)) for c in (a, a2)]
    [t.start() for t in ts]; [t.join() for t in ts]
    assert sorted(res) == [False, True] and len(rows("relevance")) == 1


def test_validation(make_client):
    w, a, b, lead = world(make_client)
    bad = [
        ("relevance", {"value": "maybe"}), ("relevance", {}), ("outcome", {"value": None}), ("outcome", {"value": "won"}),
        ("relevance", {"value": "not_relevant", "reasons": ["rude"]}),
        ("relevance", {"value": "not_relevant", "reasons": ["other"] * 9}),
        ("relevance", {"value": "relevant", "reasons": ["niche_mismatch"]}),          # reasons need a negative value
        ("outcome", {"value": "deal_secured", "reasons": ["budget_mismatch"]}),
        ("outcome", {"value": "other", "reasons": ["niche_mismatch", "audience_mismatch", "outdated_opportunity",
                                                   "incorrect_brand_information", "unsuitable_contact"]}),
        ("outcome", {"value": "other", "note": "x" * 1001}), ("outcome", {"value": "other", "note": "a\x00b"}),
        ("outcome", {"value": "other", "extra": 1}), ("outcome", {"value": "other", "reasons": "other"}),
    ]
    for kind, body in bad:
        assert put(a, lead, kind, **body).status_code == 422, (kind, body)
    assert rows() == []
    assert put(a, lead, "outcome", value="other", note="   ").json()["outcome"]["note"] is None  # blank note = no note


def test_tenant_isolation_and_private_notes(make_client):
    w, a, b, lead = world(make_client)
    put(a, lead, "outcome", value="brand_declined", note="PRIVATE-NOTE-A")
    assert b.get(f"/creators/me/leads/{lead}/feedback").status_code == 404
    assert put(b, lead, "outcome", value="deal_secured").status_code == 404
    assert put(b, lead, "relevance", value="relevant").status_code == 404
    assert q("SELECT outcome FROM leads WHERE id = :l", l=lead)[0][0] == "brand_declined"
    for path in (f"/creators/me/leads/{lead}", "/creators/me/leads", "/notifications", "/digests"):
        r = a.get(path)
        assert r.status_code in (200, 404) and "PRIVATE-NOTE-A" not in r.text, path  # notes only via /feedback
    b_leads = [i["id"] for i in b.get("/creators/me/leads?status=all").json()["items"]]
    for lid in b_leads:
        assert "PRIVATE-NOTE-A" not in b.get(f"/creators/me/leads/{lid}/feedback").text


def test_no_side_effects_on_crm_scores_status_or_notifications(make_client):
    w, a, b, lead = world(make_client)
    a.patch(f"/creators/me/leads/{lead}/status", headers=csrf_headers(a), json={"stage": "researching"})
    before = q("SELECT l.score, l.status, l.last_notified_at, l.scoring_version, r.crm_stage, "
               "(SELECT count(*) FROM crm_status_history) FROM leads l JOIN creator_brand_relationships r ON r.brand_id = l.brand_id "
               "WHERE l.id = :l", l=lead)
    put(a, lead, "relevance", value="not_relevant", reasons=["niche_mismatch"])
    put(a, lead, "outcome", value="deal_secured")
    after = q("SELECT l.score, l.status, l.last_notified_at, l.scoring_version, r.crm_stage, "
              "(SELECT count(*) FROM crm_status_history) FROM leads l JOIN creator_brand_relationships r ON r.brand_id = l.brand_id "
              "WHERE l.id = :l", l=lead)
    assert before == after and after[0][4] == "researching"
    assert q("SELECT count(*) FROM notifications")[0][0] == 0
    # CRM stage changes do not touch feedback either
    a.patch(f"/creators/me/leads/{lead}/status", headers=csrf_headers(a), json={"stage": "closed"})
    d = fb(a, lead)
    assert d["outcome"]["value"] == "deal_secured" and d["relevance"]["value"] == "not_relevant"
    assert [h["recommendation_at_the_time"]["crm_stage"] for h in d["history"]] == ["researching", "researching"]


def test_feedback_survives_matching_reruns_and_snapshots_stay_frozen(make_client):
    w, a, b, lead = world(make_client)
    put(a, lead, "relevance", value="relevant", note="keep me")
    put(a, lead, "outcome", value="awaiting_response")
    snap_before = q("SELECT score_snapshot FROM lead_feedback WHERE kind = 'relevance'")[0][0]
    x("UPDATE leads SET score = 10, scoring_version = 'm9.0-old' WHERE id = :l", l=lead)  # simulate a later re-score
    matcher().run(now=datetime.now(UTC))
    matcher().run(now=datetime.now(UTC) + timedelta(days=1))
    d = fb(a, lead)
    assert d["relevance"]["value"] == "relevant" and d["relevance"]["note"] == "keep me" and d["outcome"]["value"] == "awaiting_response"
    assert q("SELECT score_snapshot FROM lead_feedback WHERE kind = 'relevance'")[0][0] == snap_before
    assert len(d["history"]) == 2


def test_legacy_endpoint_shares_the_model(make_client):
    w, a, b, lead = world(make_client)
    r = a.post(f"/creators/me/leads/{lead}/feedback", headers=csrf_headers(a), json={"action": "unsure"})
    assert r.status_code == 200 and r.json()["relevance_feedback"] == "unsure"
    put(a, lead, "relevance", value="not_relevant", reasons=["unsuitable_contact"], note="n")
    a.post(f"/creators/me/leads/{lead}/feedback", headers=csrf_headers(a), json={"action": "not_relevant"})  # same value: no-op
    assert fb(a, lead)["relevance"]["reasons"] == ["unsuitable_contact"]
    a.post(f"/creators/me/leads/{lead}/feedback", headers=csrf_headers(a), json={"action": "clear_relevance"})
    assert fb(a, lead)["relevance"] is None
    assert [r[1] for r in rows("relevance")] == ["unsure", "not_relevant", None] and all(r[5] for r in rows("relevance"))


def test_prompts_follow_crm_stage_and_elapsed_time(make_client):
    w, a, b, lead = world(make_client)
    assert fb(a, lead)["prompt"] is None  # new lead, nothing to ask yet
    x("UPDATE leads SET first_matched_at = now() - interval '5 days' WHERE id = :l", l=lead)
    assert fb(a, lead)["prompt"]["kind"] == "relevance"
    put(a, lead, "relevance", value="relevant")
    a.patch(f"/creators/me/leads/{lead}/status", headers=csrf_headers(a), json={"stage": "contacted"})
    assert fb(a, lead)["prompt"] is None  # contacted just now
    x("UPDATE creator_brand_relationships SET first_contacted_at = now() - interval '21 days', last_contacted_at = now() - interval '20 days'")
    p = fb(a, lead)["prompt"]
    assert p["kind"] == "outcome_followup" and p["suggested_outcome"] == "no_response" and "20 days" in p["text"]
    put(a, lead, "outcome", value="no_response")
    assert fb(a, lead)["prompt"] is None  # answered: no nagging
    a.patch(f"/creators/me/leads/{lead}/status", headers=csrf_headers(a), json={"stage": "not_interested"})
    x("UPDATE leads SET outcome = NULL")
    assert "decline" in fb(a, lead)["prompt"]["text"] and "decide" in fb(a, lead)["prompt"]["text"]


def test_db_constraints_and_cascade(make_client):
    w, a, b, lead = world(make_client)
    put(a, lead, "outcome", value="other", note="n")
    cid = q("SELECT creator_id FROM leads WHERE id = :l", l=lead)[0][0]
    other = q("SELECT id FROM creator_profiles WHERE id <> :c", c=cid)[0][0]
    ins = ("INSERT INTO lead_feedback (id, lead_id, creator_id, action, kind, value, source) VALUES "
           "(gen_random_uuid(), :l, :c, :a, :k, :v, :s)")
    for params in ({"c": other, "a": "set_outcome", "k": "outcome", "v": "other", "s": "creator_reported"},   # not the lead's creator
                   {"c": cid, "a": "set_outcome", "k": "outcome", "v": None, "s": "creator_reported"},        # outcome without value
                   {"c": cid, "a": "set_outcome", "k": "outcome", "v": "other", "s": "admin"},                # unknown source
                   {"c": cid, "a": "hack", "k": "outcome", "v": "other", "s": "creator_reported"}):
        with get_sessionmaker()() as s, pytest.raises(IntegrityError):
            s.execute(text(ins), {"l": lead, **params}); s.commit()
    with get_sessionmaker()() as s, pytest.raises(IntegrityError):
        s.execute(text("UPDATE leads SET outcome = 'won' WHERE id = :l"), {"l": lead}); s.commit()
    x("DELETE FROM leads WHERE id = :l", l=lead)
    assert q("SELECT count(*) FROM lead_feedback WHERE lead_id = :l", l=lead)[0][0] == 0


def test_service_helpers_reject_bad_input():
    with pytest.raises(feedback.FeedbackError):
        feedback.clean_reasons("outcome", "deal_secured", ["other"])
    with pytest.raises(feedback.FeedbackError):
        feedback.clean_note("x" * 1001)
    assert feedback.clean_reasons("relevance", "unsure", ["other", "other", "niche_mismatch"]) == ["niche_mismatch", "other"]
