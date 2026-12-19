"""Digest lead selection. Reuses the Phase 9 notification eligibility (status active/saved, eligible, score floor,
14-day cooldown on leads.last_notified_at) and adds digest-specific rules:

  * score >= DIGEST_MIN_SCORE (default 60), at most DIGEST_MAX_LEADS (default 5), one lead per brand (best score)
  * event accepted and not expired; lead not dismissed/expired/withdrawn (status)
  * CRM stage must be new or researching: leads of brands the creator already contacted, awaits a reply from,
    or marked interested / not interested / closed are NOT recommended again by notification
  * unchanged previously notified leads are suppressed even after the cooldown (material-change fingerprint)
  * a brand notified within the cooldown is not announced again via a sibling lead (one lead per brand across digests)
  * leads already in a digest whose email is still pending/sending are skipped (no double-queueing)
Read-only: selection never changes CRM, recommendation or cooldown state."""

from __future__ import annotations

import hashlib
import json
import uuid
from dataclasses import dataclass, replace
from datetime import datetime, timedelta

from sqlalchemy import and_, exists, or_, select, text
from sqlalchemy.orm import aliased
from sqlalchemy.dialects.postgresql import distinct_on
from sqlalchemy.orm import Session

from app.matching.config import DEFAULT_CONFIG
from app.matching.notifications import notification_eligible_clause
from app.matching.presentation import opportunity_kind
from app.models import (
    Brand, CreatorBrandRelationship, CreatorProfile, DigestItem, Event, Lead, NotificationDelivery,
)
from app.notifications.config import DigestSettings

NOTIFIABLE_CRM_STAGES = ("new", "researching")
CANDIDATE_POOL = 200  # bounded read; the final list is far smaller


@dataclass(frozen=True)
class Candidate:
    lead_id: uuid.UUID
    brand_id: uuid.UUID
    event_id: uuid.UUID
    score: float
    fingerprint: str
    snapshot: dict


def fingerprint(lead: Lead, event: Event) -> str:
    """Hash of what a creator would perceive as a change. Deliberately excludes the (decaying) score value."""
    material = [event.name, event.description, event.signal_type, bool(event.creator_collaboration_confirmed),
                event.expires_at.isoformat() if event.expires_at else None,
                event.event_date.isoformat() if event.event_date else None, lead.tier]
    return hashlib.sha256(json.dumps(material, ensure_ascii=False).encode()).hexdigest()


def _reason(lead: Lead) -> str | None:
    ex = [e for e in (lead.score_breakdown.get("explanations") or []) if isinstance(e, dict) and e.get("text")]
    pick = next((e for e in ex if e.get("kind") == "inferred_relevance"), None) or next(
        (e for e in ex if e.get("kind") != "caveat"), None)
    return str(pick["text"])[:300] if pick else None


def evidence_links(s: Session, event_id: uuid.UUID, limit: int = 2) -> list[dict]:
    """Public source articles behind the event (representative first, then newest); http(s) links only."""
    rows = s.execute(text("""
        SELECT a.title, a.url, src.name FROM event_articles ea JOIN articles a ON a.id = ea.article_id
        LEFT JOIN sources src ON src.id = a.source_id WHERE ea.event_id = :e
        ORDER BY ea.is_representative DESC, a.published_at DESC NULLS LAST LIMIT 10"""), {"e": event_id}).all()
    out, seen = [], set()
    for title, url, source in rows:
        if not url or not url.startswith(("https://", "http://")) or url in seen:
            continue
        seen.add(url)
        out.append({"title": (title or "")[:200], "url": url[:500], "source": (source or "")[:80]})
        if len(out) >= limit:
            break
    return out


def snapshot(lead: Lead, event: Event, brand: Brand, stage: str, now: datetime,
             evidence: list[dict] | None = None) -> dict:
    return {"brand_name": brand.name, "brand_website": brand.website, "event_title": event.name,
            "signal_type": event.signal_type,
            "opportunity_kind": opportunity_kind(event.signal_type, event.creator_collaboration_confirmed),
            "reason": _reason(lead), "sponsorship_confirmed": bool(event.creator_collaboration_confirmed),
            "score": float(lead.score), "tier": lead.tier, "crm_stage": stage,
            "expires_at": event.expires_at.isoformat() if event.expires_at else None,
            "event_date": event.event_date.isoformat() if event.event_date else None,
            "scoring_version": lead.scoring_version, "selected_at": now.isoformat(), "evidence": evidence or []}


def select_candidates(s: Session, user_id: uuid.UUID, now: datetime, settings: DigestSettings) -> list[Candidate]:
    cfg = replace(DEFAULT_CONFIG, notification=replace(DEFAULT_CONFIG.notification, min_score=settings.digest_min_score))
    stage = CreatorBrandRelationship.crm_stage
    # one lead per brand also holds ACROSS digests: a brand notified within the cooldown is not announced again
    # through a sibling lead (the lead-level cooldown alone would let it through)
    sibling = aliased(Lead)
    brand_cooling = exists().where(sibling.creator_id == Lead.creator_id, sibling.brand_id == Lead.brand_id,
                                   sibling.last_notified_at > now - timedelta(days=cfg.notification.cooldown_days))
    pending = (select(DigestItem.lead_id)
               .join(NotificationDelivery, NotificationDelivery.digest_id == DigestItem.digest_id)
               .where(DigestItem.user_id == user_id, DigestItem.lead_id.is_not(None),
                      NotificationDelivery.channel == "email", NotificationDelivery.status.in_(("pending", "sending"))))
    q = (select(Lead, Event, Brand, stage)
         .join(CreatorProfile, CreatorProfile.id == Lead.creator_id)
         .join(Event, Event.id == Lead.event_id).join(Brand, Brand.id == Lead.brand_id)
         .outerjoin(CreatorBrandRelationship, and_(CreatorBrandRelationship.creator_id == Lead.creator_id,
                                                   CreatorBrandRelationship.brand_id == Lead.brand_id))
         .where(CreatorProfile.user_id == user_id, CreatorProfile.onboarding_completed_at.is_not(None),
                notification_eligible_clause(now, cfg), Event.status == "accepted",
                or_(Event.expires_at.is_(None), Event.expires_at > now),
                or_(stage.is_(None), stage.in_(NOTIFIABLE_CRM_STAGES)),
                Lead.id.not_in(pending), ~brand_cooling)
         .order_by(Lead.score.desc(), Lead.id).limit(CANDIDATE_POOL))
    rows = s.execute(q).all()
    if not rows:
        return []
    previous = dict(s.execute(
        select(DigestItem.lead_id, DigestItem.fingerprint).ext(distinct_on(DigestItem.lead_id))
        .where(DigestItem.user_id == user_id, DigestItem.notified_at.is_not(None),
               DigestItem.lead_id.in_([r[0].id for r in rows]))
        .order_by(DigestItem.lead_id, DigestItem.notified_at.desc())).all())
    out: list[Candidate] = []
    brands: set[uuid.UUID] = set()
    for lead, event, brand, st in rows:  # already ordered best score first
        fp = fingerprint(lead, event)
        if previous.get(lead.id) == fp or brand.id in brands:
            continue
        brands.add(brand.id)
        out.append(Candidate(lead.id, brand.id, event.id, float(lead.score), fp,
                             snapshot(lead, event, brand, st or "new", now, evidence_links(s, event.id))))
        if len(out) >= settings.digest_max_leads:
            break
    return out
