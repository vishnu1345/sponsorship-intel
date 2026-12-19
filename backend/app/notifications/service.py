"""Digest generation, transactional outbox and delivery tracking.

Flow (all state in PostgreSQL, no broker):
  generate  one transaction per user: lock the preference row (FOR UPDATE SKIP LOCKED), select leads, insert digest
            + items + in-app notification + email delivery + outbox row, advance next_digest_at, commit. UNIQUE
            (user_id, scheduled_for) makes a replay a no-op.
  dispatch  claim outbox rows atomically (UPDATE ... FOR UPDATE SKIP LOCKED), recheck consent, mark the delivery
            'sending' (committed BEFORE the network call), send, record the outcome.
  recover   claims older than DIGEST_STALE_AFTER_SECONDS: if the send had started the outcome is unknown (never
            auto-retried: a retry could duplicate the email); otherwise the job returns to pending.
Cooldown (leads.last_notified_at) moves only on a qualifying delivery: in-app persisted, or email accepted by an
SMTP server. Simulated, failed, cancelled and unknown deliveries never count."""

from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from sqlalchemy import select, text, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session, sessionmaker

from app.crawler.logfmt import kv
from app.models import (
    Digest, DigestItem, Notification, NotificationDelivery, NotificationOutbox, NotificationPreference, User,
)
from app.notifications import templates
from app.notifications.config import DEFAULT_HOUR, DEFAULT_TIMEZONE, DEFAULT_WEEKDAY, DigestSettings
from app.notifications.providers import AmbiguousDelivery, DeliveryError, EmailProvider, OutgoingEmail
from app.notifications.schedule import next_occurrence
from app.notifications.selection import select_candidates
from app.notifications.tokens import make_unsubscribe_token

logger = logging.getLogger("app.notifications.service")


@dataclass
class TickReport:
    scheduled: int = 0
    digests: int = 0
    empty: int = 0
    status: int = 0  # pilot "no new opportunities" status emails queued
    skipped: int = 0
    claimed: int = 0
    sent: int = 0
    simulated: int = 0
    cancelled: int = 0
    retried: int = 0
    failed: int = 0
    unknown: int = 0
    recovered: int = 0
    errors: int = 0
    notes: list[str] = field(default_factory=list)

    def as_dict(self) -> dict:
        return {k: v for k, v in self.__dict__.items() if k != "notes"}


# ------------------------------------------------------------------------------------------ preferences
def unsubscribe_urls(settings: DigestSettings, user_id: uuid.UUID) -> tuple[str, str]:
    token = make_unsubscribe_token(settings.jwt_secret, user_id)
    return f"{settings.app_base_url}/unsubscribe?token={token}", f"{settings.app_base_url}/api/notifications/unsubscribe?token={token}"


def initialize_schedules(sm: sessionmaker, now: datetime, batch: int) -> int:
    """Create default preference rows for onboarded users that have none, and compute next_digest_at for rows that
    have none. New users are first served at their NEXT slot (never an immediate digest)."""
    with sm() as s:
        s.execute(text("""
            INSERT INTO notification_preferences (user_id)
            SELECT u.id FROM users u JOIN creator_profiles p ON p.user_id = u.id
            WHERE u.is_active AND p.onboarding_completed_at IS NOT NULL
            ON CONFLICT (user_id) DO NOTHING"""))
        rows = s.scalars(select(NotificationPreference).where(
            NotificationPreference.next_digest_at.is_(None), NotificationPreference.digest_frequency != "disabled")
            .order_by(NotificationPreference.user_id).limit(batch).with_for_update(skip_locked=True)).all()
        for p in rows:
            p.next_digest_at = next_occurrence(p.digest_frequency, p.timezone, p.delivery_hour, p.delivery_weekday, now)
        s.commit()
        return len(rows)


def default_preferences() -> dict:
    return {"digest_frequency": "weekly", "email_opt_in": False, "in_app_enabled": True, "timezone": DEFAULT_TIMEZONE,
            "delivery_hour": DEFAULT_HOUR, "delivery_weekday": DEFAULT_WEEKDAY}


# ------------------------------------------------------------------------------------------ generation
def _mark_cooldown(s: Session, digest_id: uuid.UUID, when: datetime) -> None:
    """Record a qualifying delivery: item.notified_at + leads.last_notified_at (monotonic, never moves backwards)."""
    s.execute(text("""
        UPDATE leads SET last_notified_at = GREATEST(COALESCE(last_notified_at, :w), :w)
        WHERE id IN (SELECT lead_id FROM digest_items WHERE digest_id = :d AND lead_id IS NOT NULL)"""),
              {"d": digest_id, "w": when})
    s.execute(update(DigestItem).where(DigestItem.digest_id == digest_id).values(notified_at=when))


def generate_for(s: Session, prefs: NotificationPreference, scheduled_for: datetime, now: datetime,
                 settings: DigestSettings, trigger: str) -> str:
    """Returns 'digest' | 'status' | 'empty' | 'skipped'. Caller holds the preference row lock and commits."""
    user = s.get(User, prefs.user_id)
    email_on = prefs.email_opt_in and prefs.digest_frequency != "disabled"
    if user is None or not user.is_active or prefs.digest_frequency == "disabled" or not (email_on or prefs.in_app_enabled):
        return "skipped"
    items = select_candidates(s, prefs.user_id, now, settings)
    if not items:
        if not (settings.digest_empty_status_email and email_on and user.is_pilot and not user.is_synthetic):
            return "empty"
        # private pilot: a zero-item digest = "no new qualifying opportunities" status email (no in-app notice,
        # no cooldown: nothing was recommended)
        did = s.scalar(insert(Digest).values(
            id=uuid.uuid4(), user_id=prefs.user_id, scheduled_for=scheduled_for, frequency=prefs.digest_frequency,
            timezone=prefs.timezone, trigger=trigger, item_count=0)
            .on_conflict_do_nothing(constraint="uq_digests_user_scheduled").returning(Digest.id))
        if did is None:
            return "skipped"
        d = NotificationDelivery(digest_id=did, user_id=prefs.user_id, channel="email", status="pending",
                                 provider=settings.email_provider)
        s.add(d)
        s.flush()
        s.add(NotificationOutbox(delivery_id=d.id, user_id=prefs.user_id, max_attempts=settings.digest_max_attempts,
                                 available_at=now))
        s.flush()
        return "status"
    did = s.scalar(insert(Digest).values(
        id=uuid.uuid4(), user_id=prefs.user_id, scheduled_for=scheduled_for, frequency=prefs.digest_frequency,
        timezone=prefs.timezone, trigger=trigger, item_count=len(items))
        .on_conflict_do_nothing(constraint="uq_digests_user_scheduled").returning(Digest.id))
    if did is None:
        return "skipped"  # this occurrence already produced a digest (replay)
    for pos, c in enumerate(items, 1):
        s.add(DigestItem(digest_id=did, user_id=prefs.user_id, position=pos, lead_id=c.lead_id, brand_id=c.brand_id,
                         event_id=c.event_id, score=c.score, fingerprint=c.fingerprint, snapshot=c.snapshot))
    s.flush()
    if prefs.in_app_enabled:
        n = len(items)
        s.add(Notification(user_id=prefs.user_id, digest_id=did,
                           title=templates.subject(n),
                           body="\n".join(f"{i.snapshot['brand_name']}: {i.snapshot['event_title']}" for i in items)))
        s.add(NotificationDelivery(digest_id=did, user_id=prefs.user_id, channel="in_app", status="delivered",
                                   delivered_at=now, counted_for_cooldown=True, attempt_count=1))
        s.flush()
        _mark_cooldown(s, did, now)  # the notification is persisted and visible: a qualifying delivery
    if email_on:
        d = NotificationDelivery(digest_id=did, user_id=prefs.user_id, channel="email", status="pending",
                                 provider=settings.email_provider)
        s.add(d)
        s.flush()
        s.add(NotificationOutbox(delivery_id=d.id, user_id=prefs.user_id, max_attempts=settings.digest_max_attempts,
                                 available_at=now))
    s.flush()
    return "digest"


def generate_due(sm: sessionmaker, settings: DigestSettings, now: datetime, report: TickReport, stop=None) -> None:
    """One transaction per user. Missed occurrences collapse into one (the worker never sends a backlog)."""
    for _ in range(settings.digest_generation_batch):
        if stop is not None and stop.is_set():
            return
        with sm() as s:
            try:
                prefs = s.scalar(select(NotificationPreference).where(
                    NotificationPreference.digest_frequency != "disabled",
                    NotificationPreference.next_digest_at <= now)
                    .order_by(NotificationPreference.next_digest_at).limit(1).with_for_update(skip_locked=True))
                if prefs is None:
                    return
                due = prefs.next_digest_at
                prefs.next_digest_at = next_occurrence(prefs.digest_frequency, prefs.timezone, prefs.delivery_hour,
                                                       prefs.delivery_weekday, now)
                outcome = generate_for(s, prefs, due, now, settings, "scheduled")
                s.commit()
                report.scheduled += 1
                name = {"digest": "digests", "status": "status", "empty": "empty", "skipped": "skipped"}[outcome]
                setattr(report, name, getattr(report, name) + 1)
            except Exception as exc:  # per-user failure isolation; the row stays due and is retried next tick
                s.rollback()
                report.errors += 1
                logger.error(kv("digest.generate.error", error=type(exc).__name__))
                return  # the failing row would be picked again: stop this pass instead of spinning


def generate_now(sm: sessionmaker, settings: DigestSettings, user_id: uuid.UUID, now: datetime) -> str:
    """Manual run for one user (CLI --user-id --force). Ignores the schedule; selection rules and cooldown still
    apply. Does not move next_digest_at."""
    with sm() as s:
        prefs = s.scalar(select(NotificationPreference).where(NotificationPreference.user_id == user_id)
                         .with_for_update())
        if prefs is None:
            return "skipped"
        outcome = generate_for(s, prefs, now, now, settings, "manual")
        s.commit()
        return outcome


# --------------------------------------------------------------------------------------------- consent
def cancel_pending_email(s: Session, user_id: uuid.UUID, code: str = "consent_withdrawn") -> int:
    """Cancel email deliveries that have not started sending (pending or claimed-but-not-sending)."""
    ids = list(s.scalars(update(NotificationDelivery).where(
        NotificationDelivery.user_id == user_id, NotificationDelivery.channel == "email",
        NotificationDelivery.status == "pending").values(status="cancelled", error_code=code)
        .returning(NotificationDelivery.id)))
    if ids:
        s.execute(update(NotificationOutbox).where(
            NotificationOutbox.delivery_id.in_(ids), NotificationOutbox.status.in_(("pending", "claimed")))
            .values(status="cancelled", claimed_at=None, claim_token=None))
    return len(ids)


def unsubscribe_user(s: Session, user_id: uuid.UUID, now: datetime) -> bool:
    """Idempotent. Turns off digest EMAIL only (in-app is untouched) and cancels unsent emails. Returns whether
    anything changed. Caller commits."""
    prefs = s.scalar(select(NotificationPreference).where(NotificationPreference.user_id == user_id).with_for_update())
    changed = False
    if prefs is not None and prefs.email_opt_in:
        prefs.email_opt_in = False
        prefs.email_opted_out_at = now
        prefs.email_consent_source = "unsubscribe_link"
        changed = True
    return cancel_pending_email(s, user_id) > 0 or changed


# ---------------------------------------------------------------------------------------------- outbox
def claim_outbox(sm: sessionmaker, now: datetime, limit: int) -> list[dict]:
    with sm() as s:
        rows = s.execute(text("""
            UPDATE notification_outbox o SET status = 'claimed', claimed_at = :now, claim_token = gen_random_uuid(),
                                             attempts = o.attempts + 1
            WHERE o.id IN (SELECT id FROM notification_outbox WHERE status = 'pending' AND available_at <= :now
                           ORDER BY available_at, id LIMIT :n FOR UPDATE SKIP LOCKED)
            RETURNING o.id, o.delivery_id, o.user_id, o.claim_token, o.attempts, o.max_attempts"""),
            {"now": now, "n": limit}).mappings().all()
        s.commit()
        return [dict(r) for r in rows]


def recover_stale(sm: sessionmaker, settings: DigestSettings, now: datetime, report: TickReport) -> None:
    cutoff = now - timedelta(seconds=settings.digest_stale_after_seconds)
    with sm() as s:
        rows = s.execute(text("""
            SELECT o.id, o.delivery_id, o.attempts, o.max_attempts, d.status FROM notification_outbox o
            JOIN notification_deliveries d ON d.id = o.delivery_id
            WHERE o.status = 'claimed' AND o.claimed_at < :cutoff ORDER BY o.claimed_at LIMIT 100
            FOR UPDATE OF o SKIP LOCKED"""), {"cutoff": cutoff}).all()
        for oid, did, attempts, max_attempts, dstatus in rows:
            if dstatus == "sending":  # the send may have happened: never retry automatically
                s.execute(text("UPDATE notification_deliveries SET status='unknown', error_code='interrupted_during_send', "
                               "updated_at=:n WHERE id=:d"), {"d": did, "n": now})
                s.execute(text("UPDATE notification_outbox SET status='failed', last_error='ambiguous_outcome', "
                               "claim_token=NULL WHERE id=:o"), {"o": oid})
                report.unknown += 1
            elif attempts >= max_attempts:
                s.execute(text("UPDATE notification_deliveries SET status='failed', error_code='attempts_exhausted', "
                               "updated_at=:n WHERE id=:d AND status='pending'"), {"d": did, "n": now})
                s.execute(text("UPDATE notification_outbox SET status='failed', last_error='attempts_exhausted', "
                               "claim_token=NULL WHERE id=:o"), {"o": oid})
                report.failed += 1
            else:
                s.execute(text("UPDATE notification_outbox SET status='pending', claimed_at=NULL, claim_token=NULL, "
                               "available_at=:n WHERE id=:o"), {"o": oid, "n": now})
            report.recovered += 1
        s.commit()


def _finish(s: Session, claim: dict, *, outbox: str, delivery: str | None, code: str | None, now: datetime,
            available_at: datetime | None = None, message_id: str | None = None, delivered: bool = False) -> None:
    s.execute(text("UPDATE notification_outbox SET status=:st, last_error=:c, claimed_at=NULL, claim_token=NULL, "
                   "available_at=COALESCE(:av, available_at) WHERE id=:o AND claim_token=:t"),
              {"st": outbox, "c": code, "av": available_at, "o": claim["id"], "t": claim["claim_token"]})
    if delivery:
        s.execute(text("UPDATE notification_deliveries SET status=:st, error_code=:c, attempt_count=:a, updated_at=:n, "
                       "message_id=COALESCE(:m, message_id), delivered_at=CASE WHEN :dl THEN :n ELSE delivered_at END "
                       "WHERE id=:d"),
                  {"st": delivery, "c": code, "a": claim["attempts"], "n": now, "m": message_id, "dl": delivered,
                   "d": claim["delivery_id"]})


def process_claim(sm: sessionmaker, settings: DigestSettings, provider: EmailProvider, claim: dict,
                  now_fn, report: TickReport) -> None:
    uid, did = claim["user_id"], claim["delivery_id"]
    # --- phase 1: recheck consent and mark 'sending' (committed before the network call) --------------------------
    with sm() as s:
        prefs = s.scalar(select(NotificationPreference).where(NotificationPreference.user_id == uid).with_for_update(read=True))
        user = s.get(User, uid)
        delivery = s.get(NotificationDelivery, did)
        if delivery is None or delivery.status != "pending":
            _finish(s, claim, outbox="cancelled", delivery=None, code="not_pending", now=now_fn())
            s.commit()
            report.cancelled += 1
            return
        if prefs is None or not prefs.email_opt_in or prefs.digest_frequency == "disabled" or user is None \
                or not user.is_active:
            _finish(s, claim, outbox="cancelled", delivery="cancelled", code="consent_withdrawn", now=now_fn())
            s.commit()
            report.cancelled += 1
            return
        if user.is_synthetic or (settings.pilot_allowed_emails
                                 and user.email.lower() not in settings.pilot_allowed_emails):
            # fixture accounts are never emailed; a pilot deployment emails only its approved recipients
            _finish(s, claim, outbox="cancelled", delivery="cancelled", code="recipient_not_allowed", now=now_fn())
            s.commit()
            report.cancelled += 1
            return
        digest = s.get(Digest, delivery.digest_id)
        rows = s.scalars(select(DigestItem).where(DigestItem.digest_id == digest.id, DigestItem.user_id == uid)
                         .order_by(DigestItem.position)).all()
        items = [{"snapshot": r.snapshot, "lead_id": str(r.lead_id) if r.lead_id else None} for r in rows]
        to = user.email
        message_id = delivery.message_id or f"<digest-{did}@sponsorship-intel.local>"
        delivery.status, delivery.message_id = "sending", message_id
        s.commit()
    page_url, post_url = unsubscribe_urls(settings, uid)
    subject, text_body, html_body = templates.render(settings.app_base_url, digest.id, items, page_url)
    msg = OutgoingEmail(to=to, subject=subject, text=text_body, html=html_body, message_id=message_id,
                        unsubscribe_url=post_url)
    # --- phase 2: send ---------------------------------------------------------------------------------------------
    try:
        result = provider.send(msg)
        outcome: tuple = ("ok", result)
    except DeliveryError as exc:
        outcome = ("error", exc.code, exc.retryable)
    except AmbiguousDelivery as exc:
        outcome = ("ambiguous", exc.code)
    except Exception as exc:  # noqa: BLE001 - provider bug; it did not report acceptance
        logger.error(kv("digest.send.error", error=type(exc).__name__))
        outcome = ("error", "provider_error", True)
    # --- phase 3: record the outcome -------------------------------------------------------------------------------
    now = now_fn()
    with sm() as s:
        if outcome[0] == "ok":
            res = outcome[1]
            if res.simulated:  # nothing left the system: recorded, but NOT a notification
                _finish(s, claim, outbox="done", delivery="simulated", code=None, now=now, delivered=True)
                report.simulated += 1
            else:
                _finish(s, claim, outbox="done", delivery="sent", code=None, now=now, delivered=True)
                s.execute(update(NotificationDelivery).where(NotificationDelivery.id == did)
                          .values(counted_for_cooldown=True))
                _mark_cooldown(s, digest.id, now)
                report.sent += 1
        elif outcome[0] == "ambiguous":
            _finish(s, claim, outbox="failed", delivery="unknown", code=outcome[1], now=now)
            report.unknown += 1
        else:
            _, code, retryable = outcome
            if retryable and claim["attempts"] < claim["max_attempts"]:
                backoff = settings.digest_retry_backoff_seconds * 2 ** (claim["attempts"] - 1)
                _finish(s, claim, outbox="pending", delivery="pending", code=code, now=now,
                        available_at=now + timedelta(seconds=backoff))
                report.retried += 1
            else:
                _finish(s, claim, outbox="failed", delivery="failed", code=code, now=now)
                report.failed += 1
        s.commit()


def dispatch(sm: sessionmaker, settings: DigestSettings, provider: EmailProvider, report: TickReport,
             stop=None, now_fn=lambda: datetime.now(UTC)) -> None:
    claims = claim_outbox(sm, now_fn(), settings.digest_dispatch_batch)
    report.claimed += len(claims)
    for i, claim in enumerate(claims):
        if stop is not None and stop.is_set():
            # graceful shutdown: give unprocessed claims back immediately (nothing was sent for them)
            with sm() as s:
                for rest in claims[i:]:
                    s.execute(text("UPDATE notification_outbox SET status='pending', claimed_at=NULL, claim_token=NULL, "
                                   "attempts=attempts-1 WHERE id=:o AND claim_token=:t"),
                              {"o": rest["id"], "t": rest["claim_token"]})
                s.commit()
            return
        try:
            process_claim(sm, settings, provider, claim, now_fn, report)
        except Exception as exc:  # per-item isolation; stale recovery resolves whatever state it left
            report.errors += 1
            logger.error(kv("digest.dispatch.error", error=type(exc).__name__))


def tick(sm: sessionmaker, settings: DigestSettings, provider: EmailProvider, *, stop=None,
         now_fn=lambda: datetime.now(UTC)) -> TickReport:
    report = TickReport()
    initialize_schedules(sm, now_fn(), settings.digest_generation_batch)
    generate_due(sm, settings, now_fn(), report, stop)
    recover_stale(sm, settings, now_fn(), report)
    dispatch(sm, settings, provider, report, stop, now_fn)
    return report
