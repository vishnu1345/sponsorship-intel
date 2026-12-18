"""Creator dashboard, relationships, persistent read state and lead list search (Phase 14). SYNTHETIC data only."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from sqlalchemy import text

from app.db import get_sessionmaker
from tests.conftest import csrf_headers
from tests.digest_helpers import q
from tests.matching_helpers import matcher
from tests.test_leads_api import world_with_api_creators


def x(sql, **p):
    with get_sessionmaker()() as s:
        s.execute(text(sql), p)
        s.commit()


def world(make_client):
    w, a, b, *_ = world_with_api_creators(make_client)
    return w, a, b, a.get("/creators/me/leads").json()["items"]


def test_dashboard_requires_auth_and_metrics_match_the_data(make_client, client):
    assert client.get("/creators/me/dashboard").status_code == 401
    w, a, b, items = world(make_client)
    d = a.get("/creators/me/dashboard").json()
    n = len(items)
    high = sum(1 for i in items if i["scores"]["final"] >= 70) if "final" in items[0]["scores"] else sum(1 for i in items if i["score"] >= 70)
    m = d["metrics"]
    assert m["new_this_week"] == n and m["high_scoring"] == high and m["unread"] == n
    assert m["brands_contacted"] == 0 and m["deals_secured"] == 0  # nothing fabricated
    assert set(d["definitions"]) == set(m) and "70" in d["definitions"]["high_scoring"] and "your own report" in d["definitions"]["deals_secured"]
    assert [t["id"] for t in d["top_opportunities"]] == [i["id"] for i in items][:5]
    assert d["recent_notifications"] == [] and d["unread_notifications"] == 0 and d["crm"]["follow_ups"] == []
    # another creator's numbers are their own
    other = b.get("/creators/me/dashboard").json()
    assert other["metrics"]["new_this_week"] == b.get("/creators/me/leads").json()["total"]
    assert {t["id"] for t in other["top_opportunities"]}.isdisjoint({i["id"] for i in items})


def test_dashboard_metric_semantics_after_activity(make_client):
    w, a, b, items = world(make_client)
    lid = items[0]["id"]
    brand_id = items[0]["brand"]["id"]
    a.patch(f"/creators/me/leads/{lid}/status", headers=csrf_headers(a), json={"stage": "contacted"})
    a.put(f"/creators/me/leads/{lid}/feedback/outcome", headers=csrf_headers(a), json={"value": "deal_secured"})
    a.post(f"/creators/me/leads/{lid}/read", headers=csrf_headers(a))
    x("UPDATE leads SET first_matched_at = now() - interval '9 days' WHERE id = :l", l=lid)
    x("UPDATE creator_brand_relationships SET first_contacted_at = now() - interval '21 days', last_contacted_at = now() - interval '20 days'")
    d = a.get("/creators/me/dashboard").json()
    m = d["metrics"]
    assert m["brands_contacted"] == 1 and m["deals_secured"] == 1 and m["unread"] == len(items) - 1
    assert m["new_this_week"] == len(items) - 1  # the 9-day-old lead no longer counts as new
    f = d["crm"]["follow_ups"]
    assert len(f) == 1 and f[0]["days_since"] == 20 and f[0]["lead_id"] and d["crm"]["by_stage"]["contacted"] == 1
    # dismissing removes a lead from the open metrics but not from the reported deal count
    a.post(f"/creators/me/leads/{lid}/feedback", headers=csrf_headers(a), json={"action": "dismiss"})
    d2 = a.get("/creators/me/dashboard").json()["metrics"]
    assert d2["high_scoring"] <= m["high_scoring"] and d2["deals_secured"] == 1


def test_read_state_is_persistent_independent_and_tenant_isolated(make_client):
    w, a, b, items = world(make_client)
    lid = items[0]["id"]
    assert items[0]["read"] is False
    h = csrf_headers(a)
    assert a.post(f"/creators/me/leads/{lid}/read").status_code == 403  # CSRF
    r = a.post(f"/creators/me/leads/{lid}/read", headers=h).json()
    first = r["read_at"]
    assert r["read"] is True and a.post(f"/creators/me/leads/{lid}/read", headers=h).json()["read_at"] == first  # idempotent
    # a GET never marks as read
    other = items[1]["id"]
    a.get(f"/creators/me/leads/{other}")
    assert a.get(f"/creators/me/leads/{other}").json()["read"] is False
    assert {i["id"] for i in a.get("/creators/me/leads?unread=true").json()["items"]} == {i["id"] for i in items} - {lid}
    assert [i["id"] for i in a.get("/creators/me/leads?unread=false").json()["items"]] == [lid]
    # independent of CRM, feedback, notification state, scores
    before = q("SELECT score, status, relevance_feedback, outcome, last_notified_at FROM leads WHERE id = :l", l=lid)
    a.patch(f"/creators/me/leads/{lid}/status", headers=h, json={"stage": "researching"})
    a.put(f"/creators/me/leads/{lid}/feedback/relevance", headers=h, json={"value": "relevant"})
    assert a.get(f"/creators/me/leads/{lid}").json()["read"] is True
    after = q("SELECT score, status, relevance_feedback, outcome, last_notified_at FROM leads WHERE id = :l", l=lid)
    assert before[0][0] == after[0][0] and before[0][1] == after[0][1] and before[0][4] == after[0][4]
    assert q("SELECT count(*) FROM notifications")[0][0] == 0
    # survives a matching rerun
    matcher().run(now=datetime.now(UTC) + timedelta(days=1))
    assert a.get(f"/creators/me/leads/{lid}").json()["read"] is True
    # mark unread, then isolation
    assert a.post(f"/creators/me/leads/{lid}/unread", headers=h).json()["read"] is False
    assert b.post(f"/creators/me/leads/{lid}/read", headers=csrf_headers(b)).status_code == 404
    assert b.post(f"/creators/me/leads/{lid}/unread", headers=csrf_headers(b)).status_code == 404
    assert a.post("/creators/me/leads/read-all", headers=h).json()["marked"] == len(items)
    assert q("SELECT count(*) FROM leads WHERE read_at IS NULL AND creator_id = (SELECT creator_id FROM leads WHERE id = :l)", l=lid)[0][0] == 0
    assert q("SELECT count(*) FROM leads WHERE read_at IS NOT NULL AND creator_id <> (SELECT creator_id FROM leads WHERE id = :l)", l=lid)[0][0] == 0


def test_lead_list_search_sort_filter_pagination(make_client):
    w, a, b, items = world(make_client)
    glow = [i for i in items if i["brand"]["name"] == "Glowleaf Organics"]
    r = a.get("/creators/me/leads?q=glowleaf").json()
    assert r["total"] == len(glow) and all(i["brand"]["name"] == "Glowleaf Organics" for i in r["items"])
    assert a.get("/creators/me/leads?q=zzz-nothing").json()["total"] == 0
    assert a.get("/creators/me/leads?q=%25").json()["total"] == 0  # wildcard characters are escaped, not interpreted
    assert a.get("/creators/me/leads?q=" + "x" * 101).status_code == 422
    two = a.get("/creators/me/leads?page_size=1&page=1").json(), a.get("/creators/me/leads?page_size=1&page=2").json()
    assert two[0]["total"] == len(items) and two[0]["items"][0]["id"] != two[1]["items"][0]["id"]
    recent = [i["id"] for i in a.get("/creators/me/leads?sort=recent").json()["items"]]
    assert sorted(recent) == sorted(i["id"] for i in items)
    assert a.get("/creators/me/leads?sort=bogus").status_code == 422
    assert all(i["brand"]["name"] for i in items) and "logo_url" in items[0]["brand"]


def test_relationships_view_reuses_crm_and_is_tenant_isolated(make_client):
    w, a, b, items = world(make_client)
    assert a.get("/creators/me/relationships").json()["items"] == []
    lid = items[0]["id"]
    a.patch(f"/creators/me/leads/{lid}/status", headers=csrf_headers(a), json={"stage": "researching", "reason": "x"})
    a.post(f"/creators/me/leads/{lid}/notes", headers=csrf_headers(a), json={"content": "SYNTHETIC note"})
    a.put(f"/creators/me/leads/{lid}/feedback/outcome", headers=csrf_headers(a), json={"value": "awaiting_response"})
    rel = a.get("/creators/me/relationships").json()
    assert rel["total"] == 1 and len(rel["items"]) == 1
    it = rel["items"][0]
    assert it["stage"] == "researching" and it["opportunity_count"] >= 1 and it["best_lead_id"] and it["outcomes"] == ["awaiting_response"]
    assert it["note_count"] == 1
    assert a.get("/creators/me/relationships?stage=closed").json()["total"] == 0
    assert a.get("/creators/me/relationships?stage=bogus").status_code == 422
    assert b.get("/creators/me/relationships").json()["items"] == []  # other tenant sees nothing
    assert q("SELECT count(*) FROM creator_brand_relationships")[0][0] == 1  # no second CRM system, no new rows
