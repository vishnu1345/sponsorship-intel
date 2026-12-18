"""Notifications and digests (Phase 11). Private, tenant-owned: the user id comes only from the verified token and
every query filters on it (another user's id answers 404). State-changing routes require CSRF (except the token-
authorized unsubscribe, which uses no cookies and so is not CSRF-exposed).

    GET   /notifications/preferences            current preferences (defaults when never saved)
    PATCH /notifications/preferences            partial update (CSRF)
    GET   /notifications                        in-app notifications (newest first, paginated, unread_only)
    GET   /notifications/unread-count
    POST  /notifications/{id}/read              idempotent (CSRF)
    POST  /notifications/read-all               (CSRF)
    GET   /digests, GET /digests/{id}           history with snapshots and per-channel delivery status
    POST  /notifications/unsubscribe            PUBLIC, scoped token (query or JSON body): digest email OFF, idempotent
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from pydantic import BaseModel, ConfigDict, Field, StrictBool, field_validator
from sqlalchemy import func, select, update

from app.config import Settings, get_settings
from app.deps import AuthContext, CurrentUser, DbSession, require_csrf
from app.models import Digest, DigestItem, Notification, NotificationDelivery, NotificationPreference
from app.notifications import service
from app.notifications.schedule import next_occurrence, validate_timezone
from app.notifications.tokens import read_unsubscribe_token
from app.rate_limit import client_ip, limiter

router = APIRouter(tags=["notifications"])


def _limit(key: str, settings: Settings, maximum: int | None = None) -> None:
    maximum = settings.notifications_rate_limit_max if maximum is None else maximum
    if maximum == 0:
        return
    retry = limiter.hit(key, maximum, settings.notifications_rate_limit_window_seconds)
    if retry is not None:
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, detail="Too many requests. Try again later.",
                            headers={"Retry-After": str(retry)})


# ---------------------------------------------------------------------------------------------- preferences
class PreferencesPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    digest_frequency: Literal["daily", "weekly", "disabled"] | None = None
    email_opt_in: StrictBool | None = None  # consent must be an explicit boolean, never coerced ("yes", 1, ...)
    in_app_enabled: StrictBool | None = None
    timezone: str | None = Field(default=None, max_length=64)
    delivery_hour: int | None = Field(default=None, ge=0, le=23)
    delivery_weekday: int | None = Field(default=None, ge=0, le=6)

    @field_validator("timezone")
    @classmethod
    def _tz(cls, v: str | None) -> str | None:
        return None if v is None else validate_timezone(v)


def _prefs_out(p: NotificationPreference | None) -> dict:
    d = service.default_preferences() if p is None else {
        "digest_frequency": p.digest_frequency, "email_opt_in": p.email_opt_in, "in_app_enabled": p.in_app_enabled,
        "timezone": p.timezone, "delivery_hour": p.delivery_hour, "delivery_weekday": p.delivery_weekday}
    d["next_digest_at"] = p.next_digest_at.isoformat() if p and p.next_digest_at else None
    d["email_opted_in_at"] = p.email_opted_in_at.isoformat() if p and p.email_opted_in_at else None
    d["email_opted_out_at"] = p.email_opted_out_at.isoformat() if p and p.email_opted_out_at else None
    d["note"] = ("Digest emails are sent only after you opt in. Weekly digests go out on your chosen weekday and hour "
                 "in your timezone (default Monday 9 AM, Asia/Kolkata). Empty digests are never sent.")
    return d


@router.get("/notifications/preferences")
def get_preferences(user: CurrentUser, db: DbSession, settings: Annotated[Settings, Depends(get_settings)]) -> dict:
    _limit(f"notif|{user.id}", settings)
    return _prefs_out(db.get(NotificationPreference, user.id))


@router.patch("/notifications/preferences")
def patch_preferences(body: PreferencesPatch, ctx: Annotated[AuthContext, Depends(require_csrf)], db: DbSession,
                      settings: Annotated[Settings, Depends(get_settings)]) -> dict:
    _limit(f"notif|{ctx.user.id}", settings)
    now = datetime.now(UTC)
    db.execute(select(func.pg_advisory_xact_lock(func.hashtextextended(f"notif-prefs:{ctx.user.id}", 0))))
    p = db.scalar(select(NotificationPreference).where(NotificationPreference.user_id == ctx.user.id).with_for_update())
    if p is None:
        d = service.default_preferences()
        p = NotificationPreference(user_id=ctx.user.id, **d)
        db.add(p)
    changes = body.model_dump(exclude_none=True)
    schedule_changed = any(k in changes and getattr(p, k) != v for k, v in changes.items()
                           if k in ("digest_frequency", "timezone", "delivery_hour", "delivery_weekday"))
    if "email_opt_in" in changes and changes["email_opt_in"] != p.email_opt_in:
        if changes["email_opt_in"]:
            p.email_opted_in_at, p.email_consent_source = now, "settings"
        else:
            p.email_opted_out_at, p.email_consent_source = now, "settings"
    for k, v in changes.items():
        setattr(p, k, v)
    if schedule_changed or p.next_digest_at is None:
        p.next_digest_at = next_occurrence(p.digest_frequency, p.timezone, p.delivery_hour, p.delivery_weekday, now)
    if not p.email_opt_in or p.digest_frequency == "disabled":
        service.cancel_pending_email(db, ctx.user.id)
    p.updated_at = now
    db.commit()
    return _prefs_out(p)


# --------------------------------------------------------------------------------------- in-app notifications
def _notification_out(n: Notification) -> dict:
    return {"id": str(n.id), "kind": n.kind, "title": n.title, "body": n.body, "digest_id": str(n.digest_id),
            "created_at": n.created_at.isoformat(), "read_at": n.read_at.isoformat() if n.read_at else None}


@router.get("/notifications")
def list_notifications(user: CurrentUser, db: DbSession, settings: Annotated[Settings, Depends(get_settings)],
                       page: Annotated[int, Query(ge=1, le=10_000)] = 1,
                       page_size: Annotated[int, Query(ge=1, le=50)] = 20, unread_only: bool = False) -> dict:
    _limit(f"notif|{user.id}", settings)
    q = select(Notification).where(Notification.user_id == user.id)
    if unread_only:
        q = q.where(Notification.read_at.is_(None))
    total = db.scalar(select(func.count()).select_from(q.subquery()))
    rows = db.scalars(q.order_by(Notification.created_at.desc(), Notification.id)
                      .offset((page - 1) * page_size).limit(page_size)).all()
    return {"items": [_notification_out(n) for n in rows], "total": total, "page": page, "page_size": page_size}


@router.get("/notifications/unread-count")
def unread_count(user: CurrentUser, db: DbSession, settings: Annotated[Settings, Depends(get_settings)]) -> dict:
    _limit(f"notif|{user.id}", settings)
    return {"unread": db.scalar(select(func.count()).select_from(Notification)
                                .where(Notification.user_id == user.id, Notification.read_at.is_(None)))}


@router.post("/notifications/read-all")
def read_all(ctx: Annotated[AuthContext, Depends(require_csrf)], db: DbSession,
             settings: Annotated[Settings, Depends(get_settings)]) -> dict:
    _limit(f"notif|{ctx.user.id}", settings)
    res = db.execute(update(Notification).where(Notification.user_id == ctx.user.id, Notification.read_at.is_(None))
                     .values(read_at=datetime.now(UTC)))
    db.commit()
    return {"updated": res.rowcount}


@router.post("/notifications/{notification_id}/read")
def mark_read(notification_id: uuid.UUID, ctx: Annotated[AuthContext, Depends(require_csrf)], db: DbSession,
              settings: Annotated[Settings, Depends(get_settings)]) -> dict:
    _limit(f"notif|{ctx.user.id}", settings)
    n = db.scalar(select(Notification).where(Notification.id == notification_id, Notification.user_id == ctx.user.id)
                  .with_for_update())
    if n is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Notification not found")
    if n.read_at is None:  # idempotent: a second call keeps the first read time
        n.read_at = datetime.now(UTC)
        db.commit()
    return _notification_out(n)


# ------------------------------------------------------------------------------------------------- digests
def _channels(db, digest_ids: list[uuid.UUID], user_id: uuid.UUID) -> dict[uuid.UUID, dict]:
    out: dict[uuid.UUID, dict] = {d: {} for d in digest_ids}
    if digest_ids:
        for d in db.scalars(select(NotificationDelivery).where(NotificationDelivery.user_id == user_id,
                                                                NotificationDelivery.digest_id.in_(digest_ids))):
            out[d.digest_id][d.channel] = {"status": d.status, "provider": d.provider, "attempts": d.attempt_count,
                                           "error_code": d.error_code,
                                           "delivered_at": d.delivered_at.isoformat() if d.delivered_at else None,
                                           "counted_as_notification": d.counted_for_cooldown}
    return out


def _digest_out(d: Digest, channels: dict) -> dict:
    return {"id": str(d.id), "scheduled_for": d.scheduled_for.isoformat(), "created_at": d.created_at.isoformat(),
            "frequency": d.frequency, "timezone": d.timezone, "trigger": d.trigger, "item_count": d.item_count,
            "channels": channels}


@router.get("/digests")
def list_digests(user: CurrentUser, db: DbSession, settings: Annotated[Settings, Depends(get_settings)],
                 page: Annotated[int, Query(ge=1, le=10_000)] = 1,
                 page_size: Annotated[int, Query(ge=1, le=50)] = 20) -> dict:
    _limit(f"notif|{user.id}", settings)
    q = select(Digest).where(Digest.user_id == user.id)
    total = db.scalar(select(func.count()).select_from(q.subquery()))
    rows = db.scalars(q.order_by(Digest.scheduled_for.desc(), Digest.id)
                      .offset((page - 1) * page_size).limit(page_size)).all()
    ch = _channels(db, [d.id for d in rows], user.id)
    return {"items": [_digest_out(d, ch[d.id]) for d in rows], "total": total, "page": page, "page_size": page_size}


@router.get("/digests/{digest_id}")
def get_digest(digest_id: uuid.UUID, user: CurrentUser, db: DbSession,
               settings: Annotated[Settings, Depends(get_settings)]) -> dict:
    _limit(f"notif|{user.id}", settings)
    d = db.scalar(select(Digest).where(Digest.id == digest_id, Digest.user_id == user.id))
    if d is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Digest not found")
    items = db.scalars(select(DigestItem).where(DigestItem.digest_id == d.id, DigestItem.user_id == user.id)
                       .order_by(DigestItem.position)).all()
    out = _digest_out(d, _channels(db, [d.id], user.id)[d.id])
    out["items"] = [{"position": i.position, "lead_id": str(i.lead_id) if i.lead_id else None,
                     "score": float(i.score), "snapshot": i.snapshot,
                     "notified_at": i.notified_at.isoformat() if i.notified_at else None} for i in items]
    out["note"] = ("A snapshot of what was selected at the time. Scores rank relevance; they are not probabilities of "
                   "sponsorship. Sponsorship is confirmed only when marked so.")
    return out


# --------------------------------------------------------------------------------------------- unsubscribe
class UnsubscribeIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    token: str = Field(min_length=10, max_length=2000)


@router.post("/notifications/unsubscribe")
async def unsubscribe(request: Request, db: DbSession, settings: Annotated[Settings, Depends(get_settings)],
                      token: Annotated[str | None, Query(max_length=2000)] = None) -> dict:
    """Public (the token is the credential). Accepts the token as ?token= (RFC 8058 one-click POST) or JSON body.
    Always answers the same for a valid token, whether or not anything changed (idempotent)."""
    _limit(f"unsub|{client_ip(request)}", settings, 30)
    if token is None:
        try:
            token = UnsubscribeIn.model_validate(await request.json()).token
        except Exception:  # noqa: BLE001 - missing/invalid body
            token = None
    user_id = read_unsubscribe_token(settings.jwt_secret, token) if token else None
    if user_id is None:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, detail="This unsubscribe link is invalid.")
    service.unsubscribe_user(db, user_id, datetime.now(UTC))
    db.commit()
    return {"status": "unsubscribed", "scope": "digest_email",
            "message": "You will no longer receive digest emails. In-app notifications are unchanged."}
