"""Notification preferences, in-app notifications, digest history, unsubscribe: auth, CSRF, tenant isolation.
SYNTHETIC fixtures only."""

from __future__ import annotations

import os
import uuid
from datetime import UTC, datetime, timedelta

from app.db import get_sessionmaker
from app.notifications import service
from app.notifications.tokens import make_unsubscribe_token
from tests.conftest import csrf_headers, register_and_login
from tests.digest_helpers import last_notified, make_lead, q, set_prefs, settings
from tests.test_leads_api import onboard


def two_users(make_client):
    a, b = make_client(), make_client()
    pa, pb = onboard(a, "alice@example.com"), onboard(b, "bob@example.com")
    ua = q("SELECT user_id FROM creator_profiles WHERE id = :c", c=uuid.UUID(pa))[0][0]
    ub = q("SELECT user_id FROM creator_profiles WHERE id = :c", c=uuid.UUID(pb))[0][0]
    return a, b, uuid.UUID(pa), uuid.UUID(pb), ua, ub


def make_digest(user_id, creator_id, *brands):
    for i, brand in enumerate(brands):
        make_lead(creator_id, brand, 90 - i)
    set_prefs(user_id, in_app_enabled=True)
    assert service.generate_now(get_sessionmaker(), settings(), user_id, datetime.now(UTC)) == "digest"


def test_everything_requires_auth_and_csrf(client, make_client):
    for method, path in [("get", "/notifications/preferences"), ("get", "/notifications"), ("get", "/notifications/unread-count"),
                         ("get", "/digests"), ("get", f"/digests/{uuid.uuid4()}")]:
        assert getattr(client, method)(path).status_code == 401, path
    for method, path in [("patch", "/notifications/preferences"), ("post", "/notifications/read-all"),
                         ("post", f"/notifications/{uuid.uuid4()}/read")]:
        assert getattr(client, method)(path, json={}).status_code == 401, path
    a = make_client()
    register_and_login(a, "csrf@example.com")
    assert a.patch("/notifications/preferences", json={"digest_frequency": "daily"}).status_code == 403  # no CSRF token
    assert a.post("/notifications/read-all").status_code == 403
    assert a.patch("/notifications/preferences", json={"digest_frequency": "daily"}, headers={**csrf_headers(a), "Origin": "http://evil.example"}
                   ).status_code == 403


def test_default_preferences_are_weekly_monday_9_kolkata_with_email_off(make_client):
    a = make_client(); register_and_login(a, "new@example.com")
    p = a.get("/notifications/preferences").json()
    assert (p["digest_frequency"], p["email_opt_in"], p["in_app_enabled"], p["timezone"], p["delivery_hour"],
            p["delivery_weekday"]) == ("weekly", False, True, "Asia/Kolkata", 9, 0)
    assert q("SELECT count(*) FROM notification_preferences")[0][0] == 0  # reading creates nothing


def test_patch_preferences_validation_and_schedule(make_client):
    a = make_client(); register_and_login(a, "new@example.com"); h = csrf_headers(a)
    for bad in ({"timezone": "Mars/Base"}, {"delivery_hour": 24}, {"delivery_weekday": 7}, {"digest_frequency": "hourly"},
                {"email_opt_in": "yes"}, {"email_opt_in": 1}, {"unknown": 1}, {"user_id": str(uuid.uuid4())}):
        assert a.patch("/notifications/preferences", headers=h, json=bad).status_code == 422, bad
    r = a.patch("/notifications/preferences", headers=h, json={"email_opt_in": True, "timezone": "America/New_York",
                                                                "delivery_hour": 7, "digest_frequency": "daily"})
    assert r.status_code == 200
    p = r.json()
    assert p["email_opt_in"] and p["email_opted_in_at"] and p["timezone"] == "America/New_York" and p["next_digest_at"]
    nxt = datetime.fromisoformat(p["next_digest_at"])
    assert nxt > datetime.now(UTC) and nxt - datetime.now(UTC) <= timedelta(days=1, minutes=1)
    off = a.patch("/notifications/preferences", headers=h, json={"digest_frequency": "disabled"}).json()
    assert off["next_digest_at"] is None
    assert a.patch("/notifications/preferences", headers=h, json={"email_opt_in": False}).json()["email_opted_out_at"]


def test_opt_out_in_settings_cancels_unsent_email(make_client):
    a, b, pa, pb, ua, ub = two_users(make_client)
    make_lead(pa, "Alpha", 90)
    set_prefs(ua, email_opt_in=True, in_app_enabled=False)
    service.generate_now(get_sessionmaker(), settings(), ua, datetime.now(UTC))
    assert q("SELECT status FROM notification_deliveries")[0][0] == "pending"
    a.patch("/notifications/preferences", headers=csrf_headers(a), json={"email_opt_in": False})
    assert q("SELECT status FROM notification_deliveries")[0][0] == "cancelled"
    assert q("SELECT status FROM notification_outbox")[0][0] == "cancelled"


def test_notifications_list_unread_read_state(make_client):
    a, b, pa, pb, ua, ub = two_users(make_client)
    make_digest(ua, pa, "Alpha", "Beta")
    assert a.get("/notifications/unread-count").json() == {"unread": 1}
    items = a.get("/notifications").json()["items"]
    assert len(items) == 1 and items[0]["read_at"] is None and "Alpha" in items[0]["body"]
    nid = items[0]["id"]
    first = a.post(f"/notifications/{nid}/read", headers=csrf_headers(a)).json()["read_at"]
    again = a.post(f"/notifications/{nid}/read", headers=csrf_headers(a)).json()["read_at"]
    assert first == again  # idempotent
    assert a.get("/notifications/unread-count").json() == {"unread": 0}
    assert a.get("/notifications?unread_only=true").json()["total"] == 0
    assert a.post("/notifications/read-all", headers=csrf_headers(a)).json() == {"updated": 0}
    assert a.get("/notifications?page_size=51").status_code == 422


def test_tenant_isolation_for_notifications_and_digests(make_client):
    a, b, pa, pb, ua, ub = two_users(make_client)
    make_digest(ua, pa, "Alpha")
    nid = a.get("/notifications").json()["items"][0]["id"]
    did = a.get("/digests").json()["items"][0]["id"]
    assert b.get("/notifications").json()["total"] == 0 and b.get("/digests").json()["total"] == 0
    assert b.get("/notifications/unread-count").json() == {"unread": 0}
    assert b.post(f"/notifications/{nid}/read", headers=csrf_headers(b)).status_code == 404
    assert b.get(f"/digests/{did}").status_code == 404
    assert b.post("/notifications/read-all", headers=csrf_headers(b)).json() == {"updated": 0}
    assert a.get("/notifications/unread-count").json() == {"unread": 1}  # bob's read-all did not touch alice
    assert a.get(f"/digests/{did}").status_code == 200
    assert b.get("/notifications/preferences").json()["email_opt_in"] is False


def test_digest_history_and_detail_with_snapshot_and_delivery_status(make_client):
    a, b, pa, pb, ua, ub = two_users(make_client)
    lead_id, _ = make_lead(pa, "Alpha", 90, confirmed=True)
    make_lead(pa, "Beta", 70)
    set_prefs(ua, in_app_enabled=True, email_opt_in=True)
    service.generate_now(get_sessionmaker(), settings(), ua, datetime.now(UTC))
    listing = a.get("/digests").json()
    d = listing["items"][0]
    assert listing["total"] == 1 and d["item_count"] == 2 and d["trigger"] == "manual"
    assert d["channels"]["in_app"]["status"] == "delivered" and d["channels"]["in_app"]["counted_as_notification"] is True
    assert d["channels"]["email"]["status"] == "pending" and d["channels"]["email"]["counted_as_notification"] is False
    detail = a.get(f"/digests/{d['id']}").json()
    assert [i["snapshot"]["brand_name"] for i in detail["items"]] == ["Alpha", "Beta"]
    top = detail["items"][0]
    assert top["lead_id"] == str(lead_id) and top["snapshot"]["sponsorship_confirmed"] is True and top["notified_at"]
    assert "not probabilities" in detail["note"]
    assert "@" not in str(detail)  # no email addresses anywhere in the digest payload


def test_unsubscribe_endpoint_is_scoped_idempotent_and_needs_no_session(make_client, client):
    a, b, pa, pb, ua, ub = two_users(make_client)
    make_lead(pa, "Alpha", 90)
    set_prefs(ua, email_opt_in=True, in_app_enabled=True)
    set_prefs(ub, email_opt_in=True)
    service.generate_now(get_sessionmaker(), settings(), ua, datetime.now(UTC))
    token = make_unsubscribe_token(os.environ["JWT_SECRET"], ua)
    anon = client  # no cookies
    assert anon.post("/notifications/unsubscribe", json={"token": "nonsense-token"}).status_code == 400
    assert anon.post("/notifications/unsubscribe").status_code == 400
    assert anon.post("/notifications/unsubscribe", json={"token": token, "extra": 1}).status_code == 400
    for _ in range(2):  # the second call is a harmless repeat
        r = anon.post(f"/notifications/unsubscribe?token={token}")  # RFC 8058 one-click form
        assert r.status_code == 200 and r.json()["scope"] == "digest_email"
    r = anon.post("/notifications/unsubscribe", json={"token": token})
    assert r.status_code == 200
    p = a.get("/notifications/preferences").json()
    assert p["email_opt_in"] is False and p["in_app_enabled"] is True and p["digest_frequency"] == "weekly"
    assert q("SELECT email_opt_in FROM notification_preferences WHERE user_id = :u", u=ub)[0][0] is True  # scoped to alice only
    assert q("SELECT status FROM notification_deliveries WHERE channel = 'email'")[0][0] == "cancelled"
    assert a.get("/notifications/unread-count").json() == {"unread": 1}


def test_unsubscribe_rejects_session_tokens_and_is_rate_limited(client, monkeypatch):
    a = client; body = register_and_login(a, "x@example.com")
    access = a.cookies.get("si_access")
    assert client.post("/notifications/unsubscribe", json={"token": access}).status_code == 400  # not an unsubscribe token
    from app.config import get_settings
    monkeypatch.setattr(get_settings(), "notifications_rate_limit_window_seconds", 60)
    codes = [client.post("/notifications/unsubscribe", json={"token": "bad-token-value"}).status_code for _ in range(32)]
    assert codes[0] == 400 and codes[-1] == 429 and set(codes) == {400, 429}
