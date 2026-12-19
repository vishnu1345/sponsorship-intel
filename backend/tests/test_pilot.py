"""Private pilot: invited-only signup/login, pilot account marker, recipient allowlist, synthetic accounts never
emailed, the pilot-only "no new opportunities" status email, evidence links, and the operator test email."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from app.config import get_settings
from app.notifications import service, templates
from app.workers.digest_worker import send_test_email
from tests.conftest import login, signup
from tests.digest_helpers import RecordingProvider, make_creator, make_lead, q, set_prefs, settings

def _sm():
    from app.db import get_sessionmaker

    return get_sessionmaker()


def _due(uid):
    set_prefs(uid, digest_frequency="daily", email_opt_in=True, timezone="Asia/Kolkata", delivery_hour=9,
              next_digest_at=datetime.now(UTC) - timedelta(minutes=1))


def test_signup_and_login_are_limited_to_invited_addresses(make_client, monkeypatch):
    client = make_client()
    assert signup(client, "outsider@example.com").status_code == 201  # open before the pilot list is set
    monkeypatch.setattr(get_settings(), "pilot_allowed_emails", frozenset({"invited@example.com"}))
    r = signup(client, "stranger@example.com")
    assert r.status_code == 403 and "invited pilot" in r.json()["detail"]
    assert signup(client, "Invited@Example.com").status_code == 201
    assert q("SELECT is_pilot FROM users WHERE email = 'invited@example.com'") == [(True,)]
    assert login(client, "invited@example.com").status_code == 200
    r = login(client, "outsider@example.com")  # existing account outside the list: same answer as a bad password
    assert r.status_code == 401 and r.json()["detail"] == "Invalid email or password"


def test_email_only_to_approved_pilot_recipients_and_never_to_synthetic_accounts():
    pilot_uid, pilot_cid = make_creator("pilot@example.com")
    other_uid, other_cid = make_creator("other@example.com")
    fixture_uid, fixture_cid = make_creator("fixture@example.com")
    with _sm()() as s:
        from sqlalchemy import text

        s.execute(text("UPDATE users SET is_synthetic = true WHERE id = :u"), {"u": fixture_uid})
        s.commit()
    for uid, cid in ((pilot_uid, pilot_cid), (other_uid, other_cid), (fixture_uid, fixture_cid)):
        make_lead(cid, f"Brand{str(uid)[:6]}")
        _due(uid)
    provider = RecordingProvider()
    st = settings(pilot_allowed_emails="pilot@example.com,fixture@example.com")
    service.tick(_sm(), st, provider)
    assert [m.to for m in provider.sent] == ["pilot@example.com"]
    codes = dict(q("SELECT u.email, d.error_code FROM notification_deliveries d JOIN users u ON u.id = d.user_id "
                   "WHERE d.channel = 'email'"))
    assert codes == {"pilot@example.com": None, "other@example.com": "recipient_not_allowed",
                     "fixture@example.com": "recipient_not_allowed"}


def test_each_creator_gets_only_their_own_leads_with_evidence_links():
    a_uid, a_cid = make_creator("a@example.com")
    b_uid, b_cid = make_creator("b@example.com")
    make_lead(a_cid, "Alphabrand")
    make_lead(b_cid, "Betabrand")
    _due(a_uid)
    _due(b_uid)
    provider = RecordingProvider()
    service.tick(_sm(), settings(pilot_allowed_emails="a@example.com,b@example.com"), provider)
    by_to = {m.to: m for m in provider.sent}
    assert set(by_to) == {"a@example.com", "b@example.com"}
    assert "Alphabrand" in by_to["a@example.com"].text and "Betabrand" not in by_to["a@example.com"].text
    assert "Betabrand" in by_to["b@example.com"].text and "Alphabrand" not in by_to["b@example.com"].text
    body = by_to["a@example.com"].text
    assert "Evidence: " in body and "https://" in body.split("Evidence: ", 1)[1]
    assert templates.SPONSORSHIP_UNCONFIRMED in body and "/dashboard/opportunities/" in body


def test_pilot_status_email_when_nothing_new_and_no_repeats():
    uid, cid = make_creator("pilot@example.com")
    with _sm()() as s:
        from sqlalchemy import text

        s.execute(text("UPDATE users SET is_pilot = true WHERE id = :u"), {"u": uid})
        s.commit()
    make_lead(cid, "Gammabrand")
    _due(uid)
    st = settings(pilot_allowed_emails="pilot@example.com", digest_empty_status_email=True)
    first = RecordingProvider()
    service.tick(_sm(), st, first)
    assert len(first.sent) == 1 and "Gammabrand" in first.sent[0].text
    _due(uid)  # next day: the lead was already notified -> nothing new qualifies
    second = RecordingProvider()
    report = service.tick(_sm(), st, second)
    assert report.status == 1 and len(second.sent) == 1
    msg = second.sent[0]
    assert msg.subject == "Your sponsorship update: no new opportunities today"
    assert "No new opportunities matched your profile today" in msg.text and "Gammabrand" not in msg.text
    assert q("SELECT item_count FROM digests ORDER BY created_at") == [(1,), (0,)]
    assert q("SELECT count(*) FROM notifications")[0][0] == 1  # no in-app notice for a status email


def test_status_email_is_pilot_only_and_off_by_default():
    uid, _ = make_creator("normal@example.com")  # not a pilot account
    _due(uid)
    provider = RecordingProvider()
    report = service.tick(_sm(), settings(digest_empty_status_email=True), provider)
    assert report.empty == 1 and provider.sent == []
    with _sm()() as s:
        from sqlalchemy import text

        s.execute(text("UPDATE users SET is_pilot = true WHERE id = :u"), {"u": uid})
        s.commit()
    _due(uid)
    assert service.tick(_sm(), settings(), RecordingProvider()).empty == 1  # flag off: nothing


def test_operator_test_email_goes_only_to_an_approved_address(capsys):
    provider = RecordingProvider()
    st = settings(email_provider="smtp", smtp_host="smtp.invalid", pilot_allowed_emails="me@example.com")
    assert send_test_email(st, "someone@example.com", provider=provider) == 1 and provider.sent == []
    assert send_test_email(st, "Me@Example.com", provider=provider) == 0
    assert [m.to for m in provider.sent] == ["me@example.com"]
    out = capsys.readouterr().out
    assert "Accepted by the provider" in out and "Check the inbox" in out


def test_pilot_report_runs_every_section_and_names_no_one():
    from app.pilot_report import SECTIONS, report

    uid, cid = make_creator("pilot@example.com")
    make_lead(cid, "Deltabrand")
    with _sm()() as s:
        from sqlalchemy import text

        s.execute(text("UPDATE users SET is_pilot = true WHERE id = :u"), {"u": uid})
        s.commit()
    out = report(24)
    assert "error:" not in out and out.count(":\n") >= len(SECTIONS)
    assert "pilot creator 1: 1 new / 1 active" in out and "pilot@example.com" not in out
