"""Digest selection, generation, outbox delivery, retries, recovery, consent and worker compatibility.
SYNTHETIC fixtures only; email goes to recording providers, never a network."""

from __future__ import annotations

import threading
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import func, select, text

from app.db import get_sessionmaker
from app.models import Digest, DigestItem, Notification, NotificationDelivery, NotificationOutbox
from app.notifications import service
from app.notifications.providers import AmbiguousDelivery, ConsoleEmailProvider, DeliveryError
from app.notifications.selection import select_candidates
from tests.digest_helpers import (
    RecordingProvider, last_notified, make_creator, make_lead, q, set_prefs, set_stage, settings,
)

NOW = datetime.now(UTC)
sm = get_sessionmaker


def select_for(user_id, **kw):
    with sm()() as s:
        return select_candidates(s, user_id, datetime.now(UTC), settings(**kw))


def due_prefs(user_id, **kw):
    set_prefs(user_id, next_digest_at=datetime.now(UTC) - timedelta(minutes=1), **kw)


def run_tick(provider=None, st=None, **kw):
    return service.tick(sm(), st or settings(), provider or RecordingProvider(), **kw)


# --------------------------------------------------------------------------------------------- selection
def test_selection_rules():
    uid, cid = make_creator()
    ok, _ = make_lead(cid, "Alpha", 90)
    make_lead(cid, "Low", 59.9)  # below the digest minimum (60)
    make_lead(cid, "Expired", 80, expires_at=datetime.now(UTC) - timedelta(days=1))
    make_lead(cid, "Dismissed", 80, status="dismissed")
    make_lead(cid, "Saved", 70, status="saved")  # saved leads are still notifiable
    make_lead(cid, "Withdrawn", 80, status="withdrawn")
    make_lead(cid, "Ineligible", 80, eligible=False)
    make_lead(cid, "Rejected", 80, event_status="rejected")
    make_lead(cid, "Cooling", 80, last_notified_at=datetime.now(UTC) - timedelta(days=3))  # inside the 14-day cooldown
    old, _ = make_lead(cid, "Recovered", 66, last_notified_at=datetime.now(UTC) - timedelta(days=15))
    got = {c.snapshot["brand_name"] for c in select_for(uid)}
    assert got == {"Alpha", "Saved", "Recovered"}
    assert [c.snapshot["brand_name"] for c in select_for(uid)][0] == "Alpha"  # best score first
    assert ok and old


@pytest.mark.parametrize("stage,included", [("new", True), ("researching", True), ("contacted", False),
                                            ("awaiting_reply", False), ("interested", False),
                                            ("not_interested", False), ("closed", False)])
def test_crm_stage_gate(stage, included):
    uid, cid = make_creator()
    _, brand = make_lead(cid, "Stagey", 80)
    set_stage(cid, brand, stage)
    assert bool(select_for(uid)) is included


def test_max_five_and_one_lead_per_brand():
    uid, cid = make_creator()
    for i in range(7):
        make_lead(cid, f"Brand{i}", 90 - i)
    _, b = make_lead(cid, "Twin", 99, title="Twin top")
    make_lead(cid, "Twin", 98, brand_id=b, title="Twin second")
    got = select_for(uid)
    assert len(got) == 5 and len({c.brand_id for c in got}) == 5
    assert got[0].snapshot["event_title"] == "Twin top" and got[0].score == 99
    assert len(select_for(uid, digest_max_leads=2)) == 2


def test_brand_notified_within_cooldown_is_not_repeated_through_a_sibling_lead():
    uid, cid = make_creator()
    _, brand = make_lead(cid, "Twin", 90, last_notified_at=datetime.now(UTC) - timedelta(days=2))
    make_lead(cid, "Twin", 80, brand_id=brand, title="Twin sibling")
    other, _ = make_lead(cid, "Other", 70)
    assert [c.snapshot["brand_name"] for c in select_for(uid)] == ["Other"] and other
    with sm()() as s:
        s.execute(text("UPDATE leads SET last_notified_at = now() - interval '15 days' WHERE brand_id = :b"), {"b": brand}); s.commit()
    assert {c.snapshot["brand_name"] for c in select_for(uid)} == {"Twin", "Other"}


def test_selection_is_scoped_to_the_user_and_read_only():
    uid, cid = make_creator("a@example.com")
    uid2, cid2 = make_creator("b@example.com")
    make_lead(cid2, "OnlyB", 90)
    assert select_for(uid) == [] and len(select_for(uid2)) == 1
    before = q("SELECT count(*) FROM leads WHERE last_notified_at IS NOT NULL")[0][0]
    select_for(uid2)
    assert q("SELECT count(*) FROM leads WHERE last_notified_at IS NOT NULL")[0][0] == before == 0
    assert q("SELECT count(*) FROM creator_brand_relationships")[0][0] == 0


def test_unchanged_previously_notified_lead_is_suppressed_after_cooldown_but_changes_requalify():
    uid, cid = make_creator()
    lead, _ = make_lead(cid, "Repeat", 80)
    set_prefs(uid, in_app_enabled=True)
    assert service.generate_now(sm(), settings(), uid, datetime.now(UTC)) == "digest"
    assert last_notified(lead) is not None
    long_ago = datetime.now(UTC) - timedelta(days=20)
    q_ = text("UPDATE leads SET last_notified_at = :t WHERE id = :i")
    with sm()() as s:
        s.execute(q_, {"t": long_ago, "i": lead}); s.commit()
    assert select_for(uid) == []  # cooldown over, but nothing changed: suppressed
    with sm()() as s:  # a material change (tier) -> eligible again
        s.execute(text("UPDATE leads SET tier = 'medium' WHERE id = :i"), {"i": lead}); s.commit()
    assert len(select_for(uid)) == 1


# -------------------------------------------------------------------------------------------- generation
def test_new_user_gets_default_schedule_and_no_immediate_digest():
    uid, cid = make_creator()
    make_lead(cid, "Alpha", 90)
    rep = run_tick()
    assert rep.digests == 0
    row = q("SELECT digest_frequency, email_opt_in, in_app_enabled, timezone, delivery_hour, delivery_weekday, next_digest_at "
            "FROM notification_preferences WHERE user_id = :u", u=uid)[0]
    assert row[:6] == ("weekly", False, True, "Asia/Kolkata", 9, 0)
    nxt = row[6].astimezone(__import__("zoneinfo").ZoneInfo("Asia/Kolkata"))
    assert nxt > datetime.now(UTC) and (nxt.weekday(), nxt.hour, nxt.minute) == (0, 9, 0)
    assert q("SELECT count(*) FROM digests")[0][0] == 0


def test_due_digest_persists_snapshot_notification_and_in_app_cooldown_only():
    uid, cid = make_creator()
    lead, _ = make_lead(cid, "Alpha", 90, confirmed=True)
    make_lead(cid, "Beta", 70)
    due_prefs(uid, email_opt_in=False)
    rep = run_tick()
    assert rep.digests == 1
    with sm()() as s:
        d = s.scalar(select(Digest))
        items = s.scalars(select(DigestItem).order_by(DigestItem.position)).all()
        n = s.scalar(select(Notification))
        dl = s.scalars(select(NotificationDelivery)).all()
    assert d.item_count == 2 and d.frequency == "weekly" and d.timezone == "Asia/Kolkata" and d.trigger == "scheduled"
    assert [i.snapshot["brand_name"] for i in items] == ["Alpha", "Beta"] and items[0].snapshot["sponsorship_confirmed"]
    assert items[0].snapshot["reason"] == "Fits your beauty niche."
    assert n.read_at is None and "Alpha" in n.body and n.user_id == uid
    assert [(x.channel, x.status, x.counted_for_cooldown) for x in dl] == [("in_app", "delivered", True)]
    assert q("SELECT count(*) FROM notification_outbox")[0][0] == 0  # email not opted in: nothing queued
    assert last_notified(lead) is not None
    # snapshot survives later changes to the underlying lead / event
    with sm()() as s:
        s.execute(text("UPDATE events SET name = 'Renamed'")); s.execute(text("UPDATE leads SET score = 10, status = 'expired'")); s.commit()
    with sm()() as s:
        assert s.scalar(select(DigestItem.snapshot).where(DigestItem.position == 1))["event_title"] == "Alpha creator program"
    # next occurrence advanced: a second tick does nothing
    assert run_tick().digests == 0


def test_empty_digest_is_skipped_and_schedule_advances():
    uid, cid = make_creator()
    due_prefs(uid)
    rep = run_tick()
    assert (rep.empty, rep.digests) == (1, 0)
    assert q("SELECT count(*) FROM digests")[0][0] == 0 and q("SELECT count(*) FROM notifications")[0][0] == 0
    assert q("SELECT next_digest_at FROM notification_preferences")[0][0] > datetime.now(UTC)


def test_disabled_frequency_and_no_channel_generate_nothing():
    uid, cid = make_creator()
    make_lead(cid, "Alpha", 90)
    set_prefs(uid, digest_frequency="disabled", next_digest_at=None)
    run_tick(); assert q("SELECT count(*) FROM digests")[0][0] == 0
    due_prefs(uid, digest_frequency="weekly", in_app_enabled=False, email_opt_in=False)
    rep = run_tick()
    assert rep.skipped == 1 and q("SELECT count(*) FROM digests")[0][0] == 0
    assert service.generate_now(sm(), settings(), uid, datetime.now(UTC)) == "skipped"


def test_generation_is_idempotent_per_occurrence():
    uid, cid = make_creator()
    make_lead(cid, "Alpha", 90)
    set_prefs(uid, email_opt_in=True)
    when = datetime.now(UTC) - timedelta(minutes=5)
    with sm()() as s:
        p = s.get(__import__("app.models", fromlist=["NotificationPreference"]).NotificationPreference, uid)
        assert service.generate_for(s, p, when, datetime.now(UTC), settings(), "scheduled") == "digest"
        s.commit()
    # simulate a replay of the same occurrence (e.g. crash after commit before the worker noticed) with the cooldown
    # cleared so selection would find the lead again: the UNIQUE(user_id, scheduled_for) key still blocks a second digest
    with sm()() as s:
        s.execute(text("UPDATE leads SET last_notified_at = NULL")); s.execute(text("UPDATE digest_items SET notified_at = NULL"))
        s.execute(text("UPDATE notification_deliveries SET status = 'sent' WHERE channel = 'email'")); s.commit()
        p = s.get(__import__("app.models", fromlist=["NotificationPreference"]).NotificationPreference, uid)
        assert service.generate_for(s, p, when, datetime.now(UTC), settings(), "scheduled") == "skipped"
        s.commit()
    assert q("SELECT count(*) FROM digests")[0][0] == 1 and q("SELECT count(*) FROM notification_outbox")[0][0] == 1


def test_missed_occurrences_collapse_into_one_digest():
    uid, cid = make_creator()
    make_lead(cid, "Alpha", 90)
    set_prefs(uid, digest_frequency="daily", next_digest_at=datetime.now(UTC) - timedelta(days=9))
    run_tick(); run_tick()
    assert q("SELECT count(*) FROM digests")[0][0] == 1


def test_leads_in_unsent_email_digest_are_not_requeued():
    uid, cid = make_creator()
    make_lead(cid, "Alpha", 90)
    set_prefs(uid, email_opt_in=True, in_app_enabled=False)
    assert service.generate_now(sm(), settings(), uid, datetime.now(UTC)) == "digest"
    assert service.generate_now(sm(), settings(), uid, datetime.now(UTC)) == "empty"  # pending email still holds the lead


# --------------------------------------------------------------------------------- delivery and cooldown
def queue_email(*, in_app=False, **kw):
    uid, cid = make_creator()
    lead, brand = make_lead(cid, "Alpha", 90)
    make_lead(cid, "Beta", 80)
    set_prefs(uid, email_opt_in=True, in_app_enabled=in_app, **kw)
    assert service.generate_now(sm(), settings(), uid, datetime.now(UTC)) == "digest"
    return uid, cid, lead


def delivery():
    return q("SELECT status, error_code, attempt_count, counted_for_cooldown, message_id FROM notification_deliveries WHERE channel='email'")[0]


def test_successful_email_counts_for_cooldown_and_contains_authenticated_links():
    uid, cid, lead = queue_email()
    assert last_notified(lead) is None  # nothing counted before delivery
    prov = RecordingProvider("ok")
    rep = run_tick(prov)
    st, err, attempts, counted, mid = delivery()
    assert (st, err, attempts, counted) == ("sent", None, 1, True) and mid.startswith("<digest-") and rep.sent == 1
    assert last_notified(lead) is not None
    m = prov.sent[0]
    assert m.to == "dana@example.com" and f"/dashboard/opportunities/{lead}" in m.text and "unsubscribe?token=" in m.unsubscribe_url
    assert q("SELECT status FROM notification_outbox")[0][0] == "done"
    assert q("SELECT count(*) FROM digest_items WHERE notified_at IS NOT NULL")[0][0] == 2
    run_tick(prov); assert len(prov.sent) == 1  # a re-run sends nothing more


def test_simulated_delivery_never_counts_as_a_notification():
    uid, cid, lead = queue_email()
    rep = run_tick(ConsoleEmailProvider())
    st, _, _, counted, _ = delivery()
    assert (st, counted, rep.simulated) == ("simulated", False, 1)
    assert last_notified(lead) is None and q("SELECT count(*) FROM digest_items WHERE notified_at IS NOT NULL")[0][0] == 0


def test_retryable_failure_backs_off_then_succeeds():
    uid, cid, lead = queue_email()
    prov = RecordingProvider(DeliveryError("smtp_connect", True), "ok")
    rep = run_tick(prov)
    assert rep.retried == 1 and delivery()[:3] == ("pending", "smtp_connect", 1)
    assert last_notified(lead) is None
    ob = q("SELECT status, available_at, attempts FROM notification_outbox")[0]
    assert ob[0] == "pending" and ob[1] > datetime.now(UTC) and ob[2] == 1
    assert run_tick(prov).claimed == 0  # backoff respected
    with sm()() as s:
        s.execute(text("UPDATE notification_outbox SET available_at = now() - interval '1 second'")); s.commit()
    run_tick(prov)
    assert delivery()[:3] == ("sent", None, 2) and last_notified(lead) is not None and len(prov.sent) == 2


def test_attempts_are_bounded_and_failure_does_not_count():
    uid, cid, lead = queue_email()
    prov = RecordingProvider(*[DeliveryError("smtp_connect", True)] * 5)
    for _ in range(5):
        with sm()() as s:
            s.execute(text("UPDATE notification_outbox SET available_at = now() - interval '1 second' WHERE status = 'pending'")); s.commit()
        run_tick(prov)
    assert len(prov.sent) == 3  # DIGEST_MAX_ATTEMPTS default
    assert delivery()[:4] == ("failed", "smtp_connect", 3, False) and q("SELECT status FROM notification_outbox")[0][0] == "failed"
    assert last_notified(lead) is None


def test_permanent_failure_is_not_retried():
    uid, cid, lead = queue_email()
    prov = RecordingProvider(DeliveryError("smtp_recipient_550", False))
    run_tick(prov)
    assert delivery()[:3] == ("failed", "smtp_recipient_550", 1) and len(prov.sent) == 1 and last_notified(lead) is None


def test_ambiguous_smtp_outcome_is_recorded_unknown_never_retried_and_not_counted():
    uid, cid, lead = queue_email()
    prov = RecordingProvider(AmbiguousDelivery("smtp_data_interrupted"))
    rep = run_tick(prov)
    assert rep.unknown == 1 and delivery()[:2] == ("unknown", "smtp_data_interrupted") and delivery()[3] is False
    assert q("SELECT status FROM notification_outbox")[0][0] == "failed"
    with sm()() as s:
        s.execute(text("UPDATE notification_outbox SET available_at = now() - interval '1 hour'")); s.commit()
    run_tick(prov)
    assert len(prov.sent) == 1 and last_notified(lead) is None  # at-most-once for ambiguous outcomes


def test_email_and_in_app_outcomes_are_independent():
    uid, cid, lead = queue_email(in_app=False)
    # re-generate with both channels on, email failing permanently: in-app still delivered
    uid2, cid2 = make_creator("two@example.com")
    lead2, _ = make_lead(cid2, "Gamma", 88)
    set_prefs(uid2, email_opt_in=True, in_app_enabled=True)
    service.generate_now(sm(), settings(), uid2, datetime.now(UTC))
    run_tick(RecordingProvider(DeliveryError("smtp_recipient_550", False), DeliveryError("smtp_recipient_550", False)))
    rows = dict(((r[0], r[1]) for r in q("SELECT d.channel, d.status FROM notification_deliveries d WHERE d.user_id = :u", u=uid2)))
    assert rows == {"in_app": "delivered", "email": "failed"}
    assert last_notified(lead2) is not None  # the persisted in-app notification qualifies; the failed email did not


# ----------------------------------------------------------------------------------- recovery and claims
def claim_now():
    return service.claim_outbox(sm(), datetime.now(UTC), 10)


def test_stale_claim_before_send_returns_to_pending_and_is_then_delivered():
    uid, cid, lead = queue_email()
    assert len(claim_now()) == 1
    with sm()() as s:
        s.execute(text("UPDATE notification_outbox SET claimed_at = now() - interval '1 hour'")); s.commit()
    rep = service.TickReport(); service.recover_stale(sm(), settings(), datetime.now(UTC), rep)
    assert q("SELECT status, attempts FROM notification_outbox")[0] == ("pending", 1)
    prov = RecordingProvider(); run_tick(prov)
    assert delivery()[0] == "sent" and len(prov.sent) == 1


def test_stale_claim_during_send_is_unknown_not_resent():
    uid, cid, lead = queue_email()
    assert len(claim_now()) == 1
    with sm()() as s:
        s.execute(text("UPDATE notification_deliveries SET status = 'sending'")); s.execute(text("UPDATE notification_outbox SET claimed_at = now() - interval '1 hour'")); s.commit()
    prov = RecordingProvider(); rep = run_tick(prov)
    assert rep.unknown == 1 and delivery()[:2] == ("unknown", "interrupted_during_send") and not prov.sent and last_notified(lead) is None


def test_fresh_claim_is_not_recovered_and_claims_are_exclusive_across_workers():
    for i in range(6):
        uid, cid = make_creator(f"u{i}@example.com")
        make_lead(cid, f"B{i}", 80)
        set_prefs(uid, email_opt_in=True, in_app_enabled=False)
        service.generate_now(sm(), settings(), uid, datetime.now(UTC))
    got: list = []
    barrier = threading.Barrier(3)

    def worker():
        barrier.wait()
        got.append(service.claim_outbox(sm(), datetime.now(UTC), 4))

    ts = [threading.Thread(target=worker) for _ in range(3)]
    [t.start() for t in ts]; [t.join() for t in ts]
    ids = [c["id"] for batch in got for c in batch]
    assert len(ids) == len(set(ids)) == 6  # no row claimed twice, all claimed
    rep = service.TickReport(); service.recover_stale(sm(), settings(), datetime.now(UTC), rep)
    assert rep.recovered == 0


def test_dispatch_batch_is_bounded_and_shutdown_releases_unprocessed_claims():
    for i in range(4):
        uid, cid = make_creator(f"v{i}@example.com")
        make_lead(cid, f"C{i}", 80)
        set_prefs(uid, email_opt_in=True, in_app_enabled=False)
        service.generate_now(sm(), settings(), uid, datetime.now(UTC))
    prov = RecordingProvider()
    run_tick(prov, st=settings(digest_dispatch_batch=2))
    assert len(prov.sent) == 2 and q("SELECT count(*) FROM notification_outbox WHERE status='pending'")[0][0] == 2
    stop = threading.Event(); stop.set()
    rep = service.TickReport(); service.dispatch(sm(), settings(), prov, rep, stop)
    assert len(prov.sent) == 2 and q("SELECT count(*), max(attempts) FROM notification_outbox WHERE status='pending'")[0] == (2, 0)


# ------------------------------------------------------------------------------------------------ consent
def test_consent_is_rechecked_before_sending():
    uid, cid, lead = queue_email()
    claims = claim_now()
    set_prefs(uid, email_opt_in=False)  # withdrawn after the claim, before the send
    prov = RecordingProvider(); rep = service.TickReport()
    service.process_claim(sm(), settings(), prov, claims[0], lambda: datetime.now(UTC), rep)
    assert not prov.sent and rep.cancelled == 1 and delivery()[:2] == ("cancelled", "consent_withdrawn")
    assert q("SELECT status FROM notification_outbox")[0][0] == "cancelled" and last_notified(lead) is None


def test_unsubscribe_cancels_pending_emails_is_idempotent_and_keeps_in_app():
    uid, cid, lead = queue_email(in_app=True)
    with sm()() as s:
        assert service.unsubscribe_user(s, uid, datetime.now(UTC)) is True; s.commit()
    with sm()() as s:
        assert service.unsubscribe_user(s, uid, datetime.now(UTC)) is False; s.commit()  # second call: no change
    prefs = q("SELECT email_opt_in, in_app_enabled, email_consent_source FROM notification_preferences")[0]
    assert prefs == (False, True, "unsubscribe_link")
    assert delivery()[:2] == ("cancelled", "consent_withdrawn") and q("SELECT status FROM notification_outbox")[0][0] == "cancelled"
    prov = RecordingProvider(); run_tick(prov)
    assert not prov.sent
    assert q("SELECT count(*) FROM notifications")[0][0] == 1  # in-app notification kept
    with sm()() as s:  # unknown user: harmless no-op
        assert service.unsubscribe_user(s, __import__("uuid").uuid4(), datetime.now(UTC)) is False


def test_inactive_user_gets_nothing():
    uid, cid, lead = queue_email()
    with sm()() as s:
        s.execute(text("UPDATE users SET is_active = false")); s.commit()
    prov = RecordingProvider(); run_tick(prov)
    assert not prov.sent and delivery()[0] == "cancelled"


# ------------------------------------------------------------------------- matching-worker compatibility
def test_matching_worker_preserves_digest_state_and_digests_preserve_matching_state():
    from tests.matching_helpers import matcher
    from tests.test_leads_api import world_with_api_creators
    from tests.conftest import csrf_headers

    w, a, b, pa, pb = world_with_api_creators(lambda: __import__("fastapi.testclient", fromlist=["TestClient"]).TestClient(
        __import__("app.main", fromlist=["app"]).app))
    uid = q("SELECT user_id FROM creator_profiles WHERE id = :c", c=pa)[0][0]
    st = settings(digest_min_score=1, digest_max_leads=5)
    set_prefs(uid, in_app_enabled=True)
    before = q("SELECT id, status, score, relevance_feedback FROM leads WHERE creator_id = :c ORDER BY id", c=pa)
    assert service.generate_now(sm(), st, uid, datetime.now(UTC)) == "digest"
    marked = dict(q("SELECT id, last_notified_at FROM leads WHERE creator_id = :c AND last_notified_at IS NOT NULL", c=pa))
    assert marked
    assert q("SELECT count(*) FROM creator_brand_relationships")[0][0] == 0  # digests never write CRM state
    after = q("SELECT id, status, score, relevance_feedback FROM leads WHERE creator_id = :c ORDER BY id", c=pa)
    assert after == before  # recommendation state untouched
    snap = q("SELECT snapshot FROM digest_items ORDER BY position")
    matcher().run(now=datetime.now(UTC))  # the matching worker re-scores / reconciles
    assert dict(q("SELECT id, last_notified_at FROM leads WHERE creator_id = :c AND last_notified_at IS NOT NULL", c=pa)) == marked
    assert q("SELECT snapshot FROM digest_items ORDER BY position") == snap
    # creator CRM change after the digest does not alter it either
    lead_id = next(iter(marked))
    r = a.patch(f"/creators/me/leads/{lead_id}/status", headers=csrf_headers(a), json={"stage": "researching"})
    assert r.status_code == 200
    assert q("SELECT count(*) FROM digest_items")[0][0] == len(snap)
