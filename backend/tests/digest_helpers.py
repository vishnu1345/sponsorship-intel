"""SYNTHETIC digest fixtures: invented brands/events/leads (example.com), _test database only. Nothing here is a real
sponsorship opportunity; no email leaves the machine (recording providers / local sockets only)."""

from __future__ import annotations

import os
import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import text

from app.db import get_sessionmaker
from app.models import CreatorBrandRelationship, Lead, NotificationPreference
from app.notifications.config import DigestSettings
from app.notifications.providers import AmbiguousDelivery, DeliveryError, OutgoingEmail, SendResult
from tests.matching_helpers import add_creator, add_event, article
from tests.search_helpers import add_registry_brand


def settings(**kw) -> DigestSettings:
    base = dict(database_url=os.environ["DATABASE_URL"], jwt_secret=os.environ["JWT_SECRET"],
                app_base_url="http://localhost:3000", digest_retry_backoff_seconds=1)
    return DigestSettings(**(base | kw))


class RecordingProvider:
    """Replays scripted outcomes ('ok' | DeliveryError | AmbiguousDelivery | 'sim'); records what it was given."""

    name = "test"

    def __init__(self, *script) -> None:
        self.script = list(script)
        self.sent: list[OutgoingEmail] = []

    def send(self, message: OutgoingEmail) -> SendResult:
        self.sent.append(message)
        step = self.script.pop(0) if self.script else "ok"
        if isinstance(step, Exception):
            raise step
        return SendResult("smtp", simulated=step == "sim")


def user_of(creator_id: uuid.UUID) -> uuid.UUID:
    with get_sessionmaker()() as s:
        return s.execute(text("SELECT user_id FROM creator_profiles WHERE id = :c"), {"c": creator_id}).scalar()


def make_creator(email: str = "dana@example.com") -> tuple[uuid.UUID, uuid.UUID]:
    """(user_id, creator_profile_id)"""
    cid = add_creator(email, ["beauty"])
    return user_of(cid), cid


def set_prefs(user_id: uuid.UUID, **kw) -> None:
    with get_sessionmaker()() as s:
        p = s.get(NotificationPreference, user_id)
        if p is None:
            p = NotificationPreference(user_id=user_id)
            s.add(p)
        for k, v in kw.items():
            setattr(p, k, v)
        s.commit()


def make_lead(creator_id: uuid.UUID, brand: str, score: float = 75, *, brand_id: uuid.UUID | None = None,
              title: str | None = None, confirmed: bool = False, expires_at: datetime | None = None,
              status: str = "active", signal: str = "public_creator_recruitment", tier: str = "high",
              eligible: bool = True, last_notified_at: datetime | None = None, event_status: str = "accepted",
              reason: str = "Fits your beauty niche.") -> tuple[uuid.UUID, uuid.UUID]:
    """Returns (lead_id, brand_id). A new event per call; pass brand_id to add a second lead for one brand."""
    brand_id = brand_id or add_registry_brand(brand, description=f"SYNTHETIC {brand}", industries=[])
    ev = add_event(brand_id, title or f"{brand} creator program", signal=signal, articles=[article(f"{brand} {uuid.uuid4().hex[:6]}", None, datetime.now(UTC))],
                   status=event_status, expires_at=expires_at, confirmed=confirmed)
    now = datetime.now(UTC)
    with get_sessionmaker()() as s:
        lead = Lead(creator_id=creator_id, brand_id=brand_id, event_id=ev, intent_score=score, compatibility_score=score,
                    freshness_score=score, score=score, tier=tier, scoring_version="test-v1", status=status,
                    score_breakdown={"final": {"eligible": eligible},
                                     "explanations": [{"kind": "caveat", "text": "Caveat text."},
                                                      {"kind": "inferred_relevance", "text": reason}]},
                    first_matched_at=now - timedelta(hours=2), last_scored_at=now - timedelta(hours=1),
                    last_notified_at=last_notified_at)
        s.add(lead)
        s.commit()
        return lead.id, brand_id


def set_stage(creator_id: uuid.UUID, brand_id: uuid.UUID, stage: str) -> None:
    with get_sessionmaker()() as s:
        s.add(CreatorBrandRelationship(creator_id=creator_id, brand_id=brand_id, crm_stage=stage,
                                       **({"first_contacted_at": datetime.now(UTC), "contact_source": "creator_reported"}
                                          if stage in ("contacted", "awaiting_reply") else {})))
        s.commit()


def q(sql: str, **params):
    with get_sessionmaker()() as s:
        return s.execute(text(sql), params).all()


def last_notified(lead_id: uuid.UUID):
    return q("SELECT last_notified_at FROM leads WHERE id = :i", i=lead_id)[0][0]
