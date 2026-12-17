"""Creator-facing leads (Phase 9). Private, tenant-owned: every query is scoped to the creator profile of the
AUTHENTICATED user; no route takes a creator id. Another creator's lead answers 404 (existence not revealed).

    GET  /creators/me/matching-profile          optional matching fields (description, keywords, niches)
    PUT  /creators/me/matching-profile          replace them (CSRF for cookie sessions)
    GET  /creators/me/leads                     ranked, paginated, filterable
    GET  /creators/me/leads/{lead_id}           one lead with breakdown, reasons and evidence
    POST /creators/me/leads/{lead_id}/feedback  save | unsave | dismiss | restore | relevant | not_relevant | clear_relevance
"""

from __future__ import annotations

import re
import uuid
from datetime import UTC, datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from app.config import Settings, get_settings
from app.deps import AuthContext, CurrentUser, DbSession, require_csrf
from app.matching.notifications import is_notification_eligible, notification_eligible_clause
from app.models import (
    Brand,
    CreatorNiche,
    CreatorProfile,
    Event,
    Lead,
    LeadFeedback,
    LEAD_STATUSES,
    Niche,
)
from app.profiles import get_profile
from app.rate_limit import limiter

router = APIRouter(prefix="/creators/me", tags=["leads"])
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
SORTS = {"score": (Lead.score.desc(), Lead.id), "recent": (Lead.first_matched_at.desc(), Lead.id),
         "freshness": (Lead.freshness_score.desc(), Lead.id), "intent": (Lead.intent_score.desc(), Lead.id)}


def _profile(db: Session, user_id: uuid.UUID) -> CreatorProfile:
    profile = get_profile(db, user_id)
    if profile is None or profile.onboarding_completed_at is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Complete onboarding first")
    return profile


def _rate_limit(user_id: uuid.UUID, settings: Settings) -> None:
    if settings.leads_rate_limit_max == 0:
        return
    retry = limiter.hit(f"leads|{user_id}", settings.leads_rate_limit_max, settings.leads_rate_limit_window_seconds)
    if retry is not None:
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, detail="Too many requests. Try again later.",
                            headers={"Retry-After": str(retry)})


# ------------------------------------------------------------------------------- matching profile
class MatchingProfileIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    content_description: str | None = Field(default=None, max_length=500)
    keywords: list[str] = Field(default_factory=list, max_length=20)
    niche_ids: list[uuid.UUID] = Field(default_factory=list, max_length=10)

    @field_validator("content_description")
    @classmethod
    def _desc(cls, v: str | None) -> str | None:
        if v is None:
            return None
        v = " ".join(v.split())
        if _CONTROL.search(v):
            raise ValueError("must not contain control characters")
        return v or None

    @field_validator("keywords")
    @classmethod
    def _kw(cls, v: list[str]) -> list[str]:
        out, seen = [], set()
        for k in v:
            k = " ".join(k.split())
            if not k or len(k) > 40 or _CONTROL.search(k):
                raise ValueError("keywords must be 1-40 characters")
            if k.casefold() not in seen:
                seen.add(k.casefold())
                out.append(k)
        return out


class MatchingProfileOut(BaseModel):
    content_description: str | None
    keywords: list[str]
    niches: list[dict]
    note: str = ("Optional and creator-provided; used only to rank your own recommendations. Never shared or "
                 "used to infer anything else about you.")


def _matching_out(db: Session, profile: CreatorProfile) -> MatchingProfileOut:
    niches = db.execute(select(Niche.id, Niche.slug, Niche.name).join(CreatorNiche, CreatorNiche.niche_id == Niche.id)
                        .where(CreatorNiche.creator_profile_id == profile.id).order_by(Niche.name)).all()
    return MatchingProfileOut(content_description=profile.content_description, keywords=list(profile.keywords or []),
                              niches=[{"id": str(i), "slug": s, "name": n} for i, s, n in niches])


@router.get("/matching-profile", response_model=MatchingProfileOut)
def read_matching_profile(user: CurrentUser, db: DbSession) -> MatchingProfileOut:
    return _matching_out(db, _profile(db, user.id))


@router.put("/matching-profile", response_model=MatchingProfileOut)
def put_matching_profile(body: MatchingProfileIn, ctx: Annotated[AuthContext, Depends(require_csrf)],
                         db: DbSession) -> MatchingProfileOut:
    profile = _profile(db, ctx.user.id)
    ids = list(dict.fromkeys(body.niche_ids))
    if ids:
        found = set(db.scalars(select(Niche.id).where(Niche.id.in_(ids), Niche.is_active.is_(True))))
        if found != set(ids):
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, detail="Unknown or inactive niche id")
    profile.content_description = body.content_description
    profile.keywords = body.keywords
    db.execute(text("DELETE FROM creator_niches WHERE creator_profile_id = :c"), {"c": profile.id})
    for nid in ids:
        db.add(CreatorNiche(creator_profile_id=profile.id, niche_id=nid))
    profile.updated_at = datetime.now(UTC)
    db.commit()
    return _matching_out(db, profile)


# ------------------------------------------------------------------------------------------ leads
def _evidence(db: Session, event_id: uuid.UUID) -> list[dict]:
    rows = db.execute(text("""
        SELECT 'stored_article', a.url, a.title, s.name, a.published_at, NULL::text
        FROM event_articles ea JOIN articles a ON a.id = ea.article_id JOIN sources s ON s.id = a.source_id
        WHERE ea.event_id = :e
        UNION ALL
        SELECT d.evidence_type, d.url, d.source_title, COALESCE(src.name, split_part(split_part(d.url, '://', 2), '/', 1)),
               d.published_at, d.excerpt
        FROM discovery_candidates c JOIN discovery_evidence d ON d.candidate_id = c.id
        LEFT JOIN sources src ON src.id = d.source_id
        WHERE c.event_id = :e AND c.status = 'accepted'
        ORDER BY 5 NULLS LAST, 2"""), {"e": event_id}).all()
    seen, out = set(), []
    for kind, url, title, source, published, excerpt in rows:
        if url in seen:
            continue
        seen.add(url)
        out.append({"type": kind, "url": url, "title": title, "source": source,
                    "published_at": published.isoformat() if published else None, "verified_excerpt": excerpt})
    return out


def _lead_out(db: Session, lead: Lead, event: Event, brand: Brand, now: datetime, detail: bool) -> dict:
    b = lead.score_breakdown
    fresh = b.get("freshness", {})
    out = {
        "id": str(lead.id),
        "brand": {"id": str(brand.id), "name": brand.name, "website": brand.website, "logo_url": brand.logo_url},
        "event": {"id": str(event.id), "title": event.name, "description": event.description,
                  "signal_type": event.signal_type, "event_date": event.event_date.isoformat() if event.event_date else None,
                  "expires_at": event.expires_at.isoformat() if event.expires_at else None},
        "score": float(lead.score), "tier": lead.tier,
        "scores": {"intent": float(lead.intent_score), "compatibility": float(lead.compatibility_score),
                   "freshness": float(lead.freshness_score)},
        "freshness": {"reference_date": fresh.get("reference_date"), "date_kind": fresh.get("date_kind"),
                      "age_days": fresh.get("age_days"), "upcoming": fresh.get("upcoming")},
        "eligible": b.get("final", {}).get("eligible"),
        "sponsorship_confirmed": bool(event.creator_collaboration_confirmed),
        "sponsorship_note": ("A reviewer confirmed from the evidence that the brand is explicitly seeking creator "
                             "collaboration." if event.creator_collaboration_confirmed else
                             "Not confirmed: the evidence shows a brand signal, not that the brand wants to sponsor you."),
        "reasons": b.get("explanations", []),
        "status": lead.status, "relevance_feedback": lead.relevance_feedback,
        "notification_eligible": is_notification_eligible(lead, now),
        "first_matched_at": lead.first_matched_at.isoformat(), "last_scored_at": lead.last_scored_at.isoformat(),
        "scoring_version": lead.scoring_version,
        "score_note": "Ranking score (0-100), not a probability of sponsorship, collaboration or revenue.",
    }
    if detail:
        out["score_breakdown"] = {k: b.get(k) for k in ("formula", "final", "contributions", "intent", "compatibility",
                                                         "freshness", "retrieval")}
        out["evidence"] = _evidence(db, event.id)
        out["last_notified_at"] = lead.last_notified_at.isoformat() if lead.last_notified_at else None
    return out


@router.get("/leads")
def list_leads(
    user: CurrentUser, db: DbSession, settings: Annotated[Settings, Depends(get_settings)],
    page: Annotated[int, Query(ge=1, le=10_000)] = 1,
    page_size: Annotated[int, Query(ge=1, le=50)] = 20,
    min_score: Annotated[float | None, Query(ge=0, le=100)] = None,
    lead_status: Annotated[Literal["open", "all", *LEAD_STATUSES], Query(alias="status")] = "open",
    signal_type: Annotated[str | None, Query(pattern=r"^[a-z][a-z0-9_]{1,49}$")] = None,
    notification_eligible: bool | None = None,
    sort: Literal["score", "recent", "freshness", "intent"] = "score",
) -> dict:
    """`status=open` (default) = active + saved. Ordered by the sort key, ties broken by lead id."""
    _rate_limit(user.id, settings)
    profile = _profile(db, user.id)
    now = datetime.now(UTC)
    q = (select(Lead, Event, Brand).join(Event, Event.id == Lead.event_id).join(Brand, Brand.id == Lead.brand_id)
         .where(Lead.creator_id == profile.id))
    if lead_status == "open":
        q = q.where(Lead.status.in_(("active", "saved")))
    elif lead_status != "all":
        q = q.where(Lead.status == lead_status)
    if min_score is not None:
        q = q.where(Lead.score >= min_score)
    if signal_type:
        q = q.where(Event.signal_type == signal_type)
    if notification_eligible is not None:
        clause = notification_eligible_clause(now)
        q = q.where(clause if notification_eligible else ~clause)
    total = db.scalar(select(func.count()).select_from(q.subquery()))
    rows = db.execute(q.order_by(*SORTS[sort]).offset((page - 1) * page_size).limit(page_size)).all()
    return {"items": [_lead_out(db, lead, ev, br, now, False) for lead, ev, br in rows], "total": total,
            "page": page, "page_size": page_size}


def _owned_lead(db: Session, profile: CreatorProfile, lead_id: uuid.UUID, lock: bool = False):
    q = (select(Lead, Event, Brand).join(Event, Event.id == Lead.event_id).join(Brand, Brand.id == Lead.brand_id)
         .where(Lead.id == lead_id, Lead.creator_id == profile.id))
    row = db.execute(q.with_for_update(of=Lead) if lock else q).one_or_none()
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Lead not found")
    return row


@router.get("/leads/{lead_id}")
def get_lead(lead_id: uuid.UUID, user: CurrentUser, db: DbSession,
             settings: Annotated[Settings, Depends(get_settings)]) -> dict:
    _rate_limit(user.id, settings)
    lead, event, brand = _owned_lead(db, _profile(db, user.id), lead_id)
    return _lead_out(db, lead, event, brand, datetime.now(UTC), True)


class FeedbackIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal["save", "unsave", "dismiss", "restore", "relevant", "not_relevant", "clear_relevance"]


@router.post("/leads/{lead_id}/feedback")
def post_feedback(lead_id: uuid.UUID, body: FeedbackIn, ctx: Annotated[AuthContext, Depends(require_csrf)],
                  db: DbSession, settings: Annotated[Settings, Depends(get_settings)]) -> dict:
    """Idempotent: an action that changes nothing (saving a saved lead) records no history row.
    Feedback never changes scores or ranking weights in this phase."""
    _rate_limit(ctx.user.id, settings)
    profile = _profile(db, ctx.user.id)
    lead, event, brand = _owned_lead(db, profile, lead_id, lock=True)
    now = datetime.now(UTC)
    a = body.action
    changed = False
    if a in ("save", "unsave", "dismiss", "restore"):
        if a == "save":
            target = "saved" if lead.status in ("active", "saved", "dismissed") else None
        elif a == "dismiss":
            target = "dismissed"
        elif a == "unsave":
            target = "active" if lead.status == "saved" else lead.status
        else:  # restore a dismissed lead: back to the list (the next run re-checks eligibility)
            target = "active" if lead.status == "dismissed" else lead.status
        if target is None:
            raise HTTPException(status.HTTP_409_CONFLICT, detail=f"A {lead.status} lead cannot be saved")
        if target != lead.status:
            lead.status, lead.status_changed_at, changed = target, now, True
    else:
        target = None if a == "clear_relevance" else a
        if target != lead.relevance_feedback:
            lead.relevance_feedback, lead.feedback_at, changed = target, now, True
    if changed:
        db.add(LeadFeedback(lead_id=lead.id, creator_id=profile.id, action=a, created_at=now))
    db.commit()
    db.refresh(lead)
    return _lead_out(db, lead, event, brand, now, False) | {"recorded": changed}
