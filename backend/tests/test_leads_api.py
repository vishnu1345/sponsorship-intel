"""Creator-facing lead API: ownership, pagination, filters, detail, feedback, matching profile, rate limit.
SYNTHETIC fixtures only."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import text

from app.config import get_settings
from app.db import get_sessionmaker
from app.legal import CURRENT_TERMS_VERSION
from tests.conftest import csrf_headers, register_and_login
from tests.matching_helpers import beauty_world, matcher, niche_id


def onboard(client, email, categories=("beauty",)) -> str:
    register_and_login(client, email)
    r = client.post("/users/profile", headers=csrf_headers(client), json={
        "display_name": email.split("@")[0], "categories": list(categories), "audience_size": 5000,
        "ig_handle": email.split("@")[0].replace("-", "_"), "accept_terms": True, "terms_version": CURRENT_TERMS_VERSION})
    assert r.status_code == 201
    with get_sessionmaker()() as s:  # the API never exposes the profile id; looked up for the test only
        return str(s.execute(text("SELECT cp.id FROM creator_profiles cp JOIN users u ON u.id = cp.user_id "
                                  "WHERE u.email = :e"), {"e": email}).scalar())


def world_with_api_creators(make_client):
    w = beauty_world()
    a, b = make_client(), make_client()
    pa = onboard(a, "alice@example.com")
    pb = onboard(b, "bob@example.com", ("technology",))
    a.put("/creators/me/matching-profile", headers=csrf_headers(a),
          json={"keywords": ["serum"], "niche_ids": [str(niche_id("skincare"))]})
    matcher().run(now=datetime.now(UTC))
    return w, a, b, pa, pb


def test_requires_auth_and_onboarding(client):
    assert client.get("/creators/me/leads").status_code == 401
    register_and_login(client, "new@example.com")
    assert client.get("/creators/me/leads").status_code == 404


def test_list_own_leads_ranked_with_fields(make_client):
    w, a, b, pa, pb = world_with_api_creators(make_client)
    body = a.get("/creators/me/leads").json()
    assert body["total"] >= 2
    scores = [i["score"] for i in body["items"]]
    assert scores == sorted(scores, reverse=True)
    top = body["items"][0]
    assert top["brand"]["name"] == "Glowleaf Organics" and top["event"]["signal_type"] == "public_creator_recruitment"
    for k in ("scores", "tier", "freshness", "reasons", "status", "notification_eligible", "sponsorship_confirmed",
              "scoring_version", "first_matched_at", "last_scored_at", "score_note"):
        assert k in top
    assert top["sponsorship_confirmed"] is True
    assert "probability" in top["score_note"]
    assert "score_breakdown" not in top and "evidence" not in top  # detail only
    assert all("embedding" not in str(i).lower() for i in body["items"])


def test_cross_tenant_access_is_404(make_client):
    w, a, b, pa, pb = world_with_api_creators(make_client)
    lead_a = a.get("/creators/me/leads").json()["items"][0]["id"]
    assert b.get(f"/creators/me/leads/{lead_a}").status_code == 404
    assert b.post(f"/creators/me/leads/{lead_a}/feedback", headers=csrf_headers(b), json={"action": "dismiss"}
                  ).status_code == 404
    assert all(i["id"] != lead_a for i in b.get("/creators/me/leads?status=all").json()["items"])
    # a client-supplied creator id is not accepted anywhere
    assert a.get(f"/creators/me/leads?creator_id={pb}").status_code == 200
    assert {i["id"] for i in a.get(f"/creators/me/leads?creator_id={pb}").json()["items"]} == \
           {i["id"] for i in a.get("/creators/me/leads").json()["items"]}
    assert a.get(f"/creators/{pb}/leads").status_code == 404


def test_detail_has_breakdown_evidence_and_refs(make_client):
    w, a, *_ = world_with_api_creators(make_client)
    lead = a.get("/creators/me/leads").json()["items"][0]
    d = a.get(f"/creators/me/leads/{lead['id']}").json()
    b = d["score_breakdown"]
    assert set(b) >= {"formula", "final", "contributions", "intent", "compatibility", "freshness", "retrieval"}
    assert d["evidence"] and d["evidence"][0]["url"].startswith("https://fixtures.example.com/")
    assert d["last_notified_at"] is None
    assert a.get(f"/creators/me/leads/{uuid.uuid4()}").status_code == 404


def test_pagination_filters_and_stable_order(make_client):
    w, a, *_ = world_with_api_creators(make_client)
    total = a.get("/creators/me/leads").json()["total"]
    pages = [a.get(f"/creators/me/leads?page={p}&page_size=1").json()["items"] for p in range(1, total + 1)]
    assert [p[0]["id"] for p in pages] == [i["id"] for i in a.get("/creators/me/leads?page_size=50").json()["items"]]
    assert a.get("/creators/me/leads?page_size=51").status_code == 422
    assert a.get("/creators/me/leads?min_score=101").status_code == 422
    high = a.get("/creators/me/leads?min_score=70").json()["items"]
    assert all(i["score"] >= 70 for i in high)
    sig = a.get("/creators/me/leads?signal_type=product_launch").json()["items"]
    assert all(i["event"]["signal_type"] == "product_launch" for i in sig)
    for sort in ("recent", "freshness", "intent"):
        assert a.get(f"/creators/me/leads?sort={sort}").status_code == 200
    assert a.get("/creators/me/leads?sort=random").status_code == 422


def test_viewing_does_not_set_last_notified(make_client):
    w, a, *_ = world_with_api_creators(make_client)
    lid = a.get("/creators/me/leads").json()["items"][0]["id"]
    a.get(f"/creators/me/leads/{lid}")
    with get_sessionmaker()() as s:
        assert s.execute(text("SELECT count(*) FROM leads WHERE last_notified_at IS NOT NULL")).scalar() == 0


def test_notification_eligibility_filter(make_client):
    w, a, *_ = world_with_api_creators(make_client)
    lid = a.get("/creators/me/leads").json()["items"][0]["id"]
    with get_sessionmaker()() as s, s.begin():  # LABELLED TEST FIXTURE: simulated delivery
        s.execute(text("UPDATE leads SET last_notified_at = now() WHERE id = :i"), {"i": lid})
    eligible = {i["id"] for i in a.get("/creators/me/leads?notification_eligible=true").json()["items"]}
    cooling = {i["id"] for i in a.get("/creators/me/leads?notification_eligible=false").json()["items"]}
    assert lid not in eligible and lid in cooling
    assert lid in {i["id"] for i in a.get("/creators/me/leads").json()["items"]}  # still visible


def test_feedback_states_history_and_idempotency(make_client):
    w, a, *_ = world_with_api_creators(make_client)
    lid = a.get("/creators/me/leads").json()["items"][0]["id"]
    post = lambda action: a.post(f"/creators/me/leads/{lid}/feedback", headers=csrf_headers(a),  # noqa: E731
                                 json={"action": action})
    assert post("save").json()["status"] == "saved"
    assert post("save").json()["recorded"] is False
    assert post("relevant").json()["relevance_feedback"] == "relevant"
    assert post("dismiss").json()["status"] == "dismissed"
    assert lid not in {i["id"] for i in a.get("/creators/me/leads").json()["items"]}
    assert lid in {i["id"] for i in a.get("/creators/me/leads?status=dismissed").json()["items"]}
    assert post("restore").json()["status"] == "active"
    assert post("hack").status_code == 422
    assert a.post(f"/creators/me/leads/{lid}/feedback", json={"action": "save"}).status_code == 403  # CSRF
    with get_sessionmaker()() as s:
        actions = [r[0] for r in s.execute(text("SELECT action FROM lead_feedback WHERE lead_id = :l ORDER BY created_at, "
                                                "id"), {"l": lid})]
        score = s.execute(text("SELECT score FROM leads WHERE id = :l"), {"l": lid}).scalar()
    assert sorted(actions) == sorted(["save", "relevant", "dismiss", "restore"])
    # rerun preserves creator feedback; feedback does not change the score
    post("dismiss")
    matcher().run(now=datetime.now(UTC))
    d = a.get(f"/creators/me/leads/{lid}").json()
    assert d["status"] == "dismissed" and d["relevance_feedback"] == "relevant"
    assert abs(float(score) - d["score"]) < 1


def test_matching_profile_put_validates_and_is_private(make_client):
    beauty_world()
    a = make_client()
    onboard(a, "carol@example.com")
    h = csrf_headers(a)
    ok = a.put("/creators/me/matching-profile", headers=h,
               json={"content_description": "  Skincare   reviews ", "keywords": ["Serum", "serum", "SPF"],
                     "niche_ids": [str(niche_id("skincare"))]})
    assert ok.status_code == 200
    assert ok.json()["content_description"] == "Skincare reviews" and ok.json()["keywords"] == ["Serum", "SPF"]
    assert a.put("/creators/me/matching-profile", headers=h, json={"niche_ids": [str(uuid.uuid4())]}).status_code == 422
    assert a.put("/creators/me/matching-profile", headers=h, json={"keywords": ["x" * 41]}).status_code == 422
    assert a.put("/creators/me/matching-profile", headers=h, json={"creator_id": str(uuid.uuid4())}).status_code == 422
    assert a.put("/creators/me/matching-profile", json={}).status_code == 403
    assert a.get("/creators/me/matching-profile").json()["niches"][0]["slug"] == "skincare"
    # optional fields: onboarding still works without them, and the profile response is unchanged in shape
    assert "content_description" not in a.get("/users/profile").json()


def test_rate_limited(make_client, monkeypatch):
    w, a, *_ = world_with_api_creators(make_client)
    s = get_settings()
    monkeypatch.setattr(s, "leads_rate_limit_max", 2)
    a.get("/creators/me/leads")
    a.get("/creators/me/leads")
    r = a.get("/creators/me/leads")
    assert r.status_code == 429 and "Retry-After" in r.headers


def test_search_does_not_expose_creator_data(make_client):
    w, a, *_ = world_with_api_creators(make_client)
    r = a.get("/search?q=serum&mode=keyword&type=all").json()
    assert set(r) >= {"articles", "brands", "niches"} and "creators" not in r and "leads" not in r
    assert datetime.now(UTC) - timedelta(days=1) < datetime.now(UTC)
