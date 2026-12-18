"""Creator-facing leads (Phase 9). Private, tenant-owned: every query is scoped to the creator profile of the
AUTHENTICATED user; no route takes a creator id. Another creator's lead answers 404 (existence not revealed).

    GET  /creators/me/matching-profile          optional matching fields (description, keywords, niches)
    PUT  /creators/me/matching-profile          replace them (CSRF for cookie sessions)
    GET  /creators/me/leads                     ranked, paginated, filterable
    GET  /creators/me/leads/{lead_id}           one lead with breakdown, reasons and evidence
    POST /creators/me/leads/{lead_id}/feedback  save | unsave | dismiss | restore | relevant | not_relevant | clear_relevance
Phase 10 (CRM; the stage belongs to the creator-brand relationship shared by all leads of that brand):
    PATCH  /creators/me/leads/{lead_id}/status            manual CRM stage change (CSRF)
    GET    /creators/me/leads/{lead_id}/status-history
    GET    /creators/me/leads/{lead_id}/notes
    POST   /creators/me/leads/{lead_id}/notes             (CSRF)
    PATCH  /creators/me/leads/{lead_id}/notes/{note_id}   (CSRF)
    DELETE /creators/me/leads/{lead_id}/notes/{note_id}   (CSRF)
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

from app import crm, feedback
from app.config import Settings, get_settings
from app.deps import AuthContext, CurrentUser, DbSession, require_csrf
from app.matching.notifications import is_notification_eligible, notification_eligible_clause
from app.matching.presentation import opportunity_kind
from app.matching.requests import current_fingerprint, request_match
from app.models import (
    CRM_STAGES,
    Brand,
    BrandNiche,
    BrandTaxonomyTerm,
    CreatorBrandNote,
    CreatorBrandRelationship,
    CreatorNiche,
    CreatorProfile,
    Event,
    Lead,
    LeadFeedback,
    LEAD_STATUSES,
    Niche,
    brand_classifications,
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
    before = current_fingerprint(db, profile.id)
    profile.content_description = body.content_description
    profile.keywords = body.keywords
    db.execute(text("DELETE FROM creator_niches WHERE creator_profile_id = :c"), {"c": profile.id})
    for nid in ids:
        db.add(CreatorNiche(creator_profile_id=profile.id, niche_id=nid))
    profile.updated_at = datetime.now(UTC)
    db.flush()
    after = current_fingerprint(db, profile.id)
    if after != before and profile.onboarding_completed_at is not None:
        request_match(db, profile.id, "matching_profile", after)  # async re-match (Phase 15D), same transaction
    db.commit()
    return _matching_out(db, profile)


# ------------------------------------------------------------------------------------------ leads
def _evidence(db: Session, event_id: uuid.UUID) -> list[dict]:
    """Supporting evidence of the event: its grouped stored articles and the verified evidence of accepted
    discovery candidates. Only stored, bounded fields (titles, summaries, verified excerpts <= 500 chars); never
    page bodies, prompts or agent reasoning. Text is returned as plain text (the frontend renders it as text)."""
    rows = db.execute(text("""
        SELECT 'stored_article' AS kind, a.url, a.title, s.name AS source, a.published_at, a.fetched_at AS retrieved_at,
               a.summary, NULL::text AS excerpt, NULL::text AS claim, ea.is_representative
        FROM event_articles ea JOIN articles a ON a.id = ea.article_id JOIN sources s ON s.id = a.source_id
        WHERE ea.event_id = :e
        UNION ALL
        SELECT d.evidence_type, d.url, d.source_title,
               COALESCE(src.name, split_part(split_part(d.url, '://', 2), '/', 1)), d.published_at, d.retrieved_at,
               NULL::text, d.excerpt, d.supports_claim, false
        FROM discovery_candidates c JOIN discovery_evidence d ON d.candidate_id = c.id
        LEFT JOIN sources src ON src.id = d.source_id
        WHERE c.event_id = :e AND c.status = 'accepted'
        ORDER BY 5 NULLS LAST, 2"""), {"e": event_id}).all()
    seen, out = set(), []
    for kind, url, title, source, published, retrieved, summary, excerpt, claim, representative in rows:
        if url in seen:
            continue
        seen.add(url)
        out.append({"type": kind, "url": url, "title": title, "source": source,
                    "published_at": published.isoformat() if published else None,
                    "retrieved_at": retrieved.isoformat() if retrieved else None,
                    "summary": summary, "verified_excerpt": excerpt, "supports_claim": claim,
                    "representative": bool(representative)})
    return out


def _brand_detail(db: Session, brand: Brand) -> dict:
    terms = db.execute(select(BrandTaxonomyTerm.classification_type, BrandTaxonomyTerm.key, BrandTaxonomyTerm.label)
                       .join(brand_classifications, brand_classifications.c.term_id == BrandTaxonomyTerm.id)
                       .where(brand_classifications.c.brand_id == brand.id)
                       .order_by(BrandTaxonomyTerm.sort_order, BrandTaxonomyTerm.key)).all()
    niches = db.execute(select(Niche.id, Niche.slug, Niche.name).join(BrandNiche, BrandNiche.niche_id == Niche.id)
                        .where(BrandNiche.brand_id == brand.id, Niche.is_active.is_(True)).order_by(Niche.name)).all()
    return {"description": brand.description, "country_code": brand.country_code,
            "industries": [{"key": k, "label": lab} for t, k, lab in terms if t == "industry"],
            "business_models": [{"key": k, "label": lab} for t, k, lab in terms if t == "business_model"],
            "niches": [{"id": str(i), "slug": sl, "name": n} for i, sl, n in niches]}


def _crm_out(rel: CreatorBrandRelationship | None) -> dict:
    stage = rel.crm_stage if rel else "new"
    return {"stage": stage, "stage_label": crm.STAGE_LABELS[stage], "relationship_id": str(rel.id) if rel else None,
            "first_contacted_at": rel.first_contacted_at.isoformat() if rel and rel.first_contacted_at else None,
            "last_contacted_at": rel.last_contacted_at.isoformat() if rel and rel.last_contacted_at else None,
            "contact_source": rel.contact_source if rel else None,
            "updated_at": rel.updated_at.isoformat() if rel else None}


def _lead_out(db: Session, lead: Lead, event: Event, brand: Brand, now: datetime, detail: bool,
              rel: CreatorBrandRelationship | None = None) -> dict:
    b = lead.score_breakdown
    fresh = b.get("freshness", {})
    kind = opportunity_kind(event.signal_type, event.creator_collaboration_confirmed, event.explicit_open_call)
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
        "opportunity_kind": kind,
        "crm": _crm_out(rel),
        "sponsorship_confirmed": bool(event.creator_collaboration_confirmed),
        "sponsorship_note": ("A reviewer confirmed from the evidence that the brand is explicitly seeking creator "
                             "collaboration." if event.creator_collaboration_confirmed else
                             "The source explicitly invites creators to take part (detected automatically from the "
                             "quoted text; not confirmed by a reviewer)." if event.explicit_open_call else
                             "Not confirmed: the evidence shows a brand signal, not that the brand wants to sponsor you."),
        # Phase 15B: how the opportunity was established (separate from the ranking score)
        "basis": {"observed_fact": event.observed_fact,
                  "open_call_observed": bool(event.explicit_open_call),
                  "selection": ("reviewer" if event.review_source in ("manual", "discovery_candidate")
                                else "automatic" if event.review_source == "auto_policy" else None),
                  "evidence_confidence": event.evidence_confidence},
        "reasons": b.get("explanations", []),
        "status": lead.status, "relevance_feedback": lead.relevance_feedback,
        "read": lead.read_at is not None, "read_at": lead.read_at.isoformat() if lead.read_at else None,
        "notification_eligible": is_notification_eligible(lead, now),
        "first_matched_at": lead.first_matched_at.isoformat(), "last_scored_at": lead.last_scored_at.isoformat(),
        "scoring_version": lead.scoring_version,
        "score_note": "Ranking score (0-100), not a probability of sponsorship, collaboration or revenue.",
    }
    if detail:
        out["score_breakdown"] = {k: b.get(k) for k in ("formula", "final", "contributions", "intent", "compatibility",
                                                         "freshness", "retrieval")}
        out["evidence"] = _evidence(db, event.id)
        out["rationale"] = b.get("rationale")  # Phase 15D: structured basis from the actual scoring inputs
        out["last_notified_at"] = lead.last_notified_at.isoformat() if lead.last_notified_at else None
        out["brand"] |= _brand_detail(db, brand)
        out["event"] |= {"status": event.status, "event_date_source": event.event_date_source,
                         "first_seen_at": event.first_seen_at.isoformat(),
                         "first_published_at": min((e["published_at"] for e in out["evidence"] if e["published_at"]),
                                                   default=None),
                         "collaboration_confirmed": event.creator_collaboration_confirmed,
                         "has_unresolved_information": event.has_unresolved_information,
                         "min_audience_size": event.min_audience_size}
        out["crm"]["related_leads"] = [{"id": str(i), "title": t, "status": st}
                                       for i, t, st in crm.leads_for_brand(db, lead.creator_id, lead.brand_id)
                                       if i != lead.id]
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
    crm_stage: Annotated[Literal[*CRM_STAGES] | None, Query()] = None,
    sort: Literal["score", "recent", "freshness", "intent"] = "score",
    search: Annotated[str | None, Query(alias="q", max_length=100)] = None,
    unread: bool | None = None,
) -> dict:
    """`status=open` (default) = active + saved. Ordered by the sort key, ties broken by lead id."""
    _rate_limit(user.id, settings)
    profile = _profile(db, user.id)
    now = datetime.now(UTC)
    q = (select(Lead, Event, Brand, CreatorBrandRelationship).join(Event, Event.id == Lead.event_id)
         .join(Brand, Brand.id == Lead.brand_id)
         .outerjoin(CreatorBrandRelationship, (CreatorBrandRelationship.creator_id == Lead.creator_id)
                    & (CreatorBrandRelationship.brand_id == Lead.brand_id))
         .where(Lead.creator_id == profile.id))
    if crm_stage is not None:
        stage = func.coalesce(CreatorBrandRelationship.crm_stage, "new")
        q = q.where(stage == crm_stage)
    if lead_status == "open":
        q = q.where(Lead.status.in_(("active", "saved")))
    elif lead_status != "all":
        q = q.where(Lead.status == lead_status)
    if min_score is not None:
        q = q.where(Lead.score >= min_score)
    if search and search.strip():  # brand or event title (plain substring, wildcards escaped)
        like = "%" + search.strip().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        q = q.where(Brand.name.ilike(like, escape="\\") | Event.name.ilike(like, escape="\\"))
    if unread is not None:
        q = q.where(Lead.read_at.is_(None) if unread else Lead.read_at.is_not(None))
    if signal_type:
        q = q.where(Event.signal_type == signal_type)
    if notification_eligible is not None:
        clause = notification_eligible_clause(now)
        q = q.where(clause if notification_eligible else ~clause)
    total = db.scalar(select(func.count()).select_from(q.subquery()))
    rows = db.execute(q.order_by(*SORTS[sort]).offset((page - 1) * page_size).limit(page_size)).all()
    return {"items": [_lead_out(db, lead, ev, br, now, False, rel) for lead, ev, br, rel in rows], "total": total,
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
    rel = crm.get_relationship(db, lead.creator_id, lead.brand_id)
    return _lead_out(db, lead, event, brand, datetime.now(UTC), True, rel)


@router.post("/leads/read-all")
def mark_all_read(ctx: Annotated[AuthContext, Depends(require_csrf)], db: DbSession,
                  settings: Annotated[Settings, Depends(get_settings)]) -> dict:
    """Marks the creator's own open (active/saved) leads as seen. Read state is its own flag: it never touches CRM,
    feedback, scores or notification state."""
    _rate_limit(ctx.user.id, settings)
    profile = _profile(db, ctx.user.id)
    n = db.execute(text("UPDATE leads SET read_at = now() WHERE creator_id = :c AND read_at IS NULL "
                        "AND status IN ('active', 'saved')"), {"c": profile.id}).rowcount
    db.commit()
    return {"marked": n}


def _set_read(lead_id: uuid.UUID, ctx: AuthContext, db: Session, settings: Settings, read: bool) -> dict:
    _rate_limit(ctx.user.id, settings)
    lead, _event, _brand = _owned_lead(db, _profile(db, ctx.user.id), lead_id, lock=True)
    if read and lead.read_at is None:
        lead.read_at = datetime.now(UTC)
    elif not read:
        lead.read_at = None
    db.commit()
    return {"id": str(lead.id), "read": lead.read_at is not None, "read_at": lead.read_at.isoformat() if lead.read_at else None}


@router.post("/leads/{lead_id}/read")
def mark_read(lead_id: uuid.UUID, ctx: Annotated[AuthContext, Depends(require_csrf)], db: DbSession,
              settings: Annotated[Settings, Depends(get_settings)]) -> dict:
    return _set_read(lead_id, ctx, db, settings, True)


@router.post("/leads/{lead_id}/unread")
def mark_unread(lead_id: uuid.UUID, ctx: Annotated[AuthContext, Depends(require_csrf)], db: DbSession,
                settings: Annotated[Settings, Depends(get_settings)]) -> dict:
    return _set_read(lead_id, ctx, db, settings, False)


class FeedbackIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal["save", "unsave", "dismiss", "restore", "relevant", "not_relevant", "unsure", "clear_relevance"]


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
        # Shared with the Phase 13 detail endpoints: snapshot + history. Value-only: existing reasons/notes are kept.
        rel0 = crm.get_relationship(db, lead.creator_id, lead.brand_id)
        changed = feedback.set_relevance(db, lead, rel0, None if a == "clear_relevance" else a, [], None, now,
                                         with_details=False)
    if changed and a in ("save", "unsave", "dismiss", "restore"):
        db.add(LeadFeedback(lead_id=lead.id, creator_id=profile.id, action=a, created_at=now))
    db.commit()
    db.refresh(lead)
    rel = crm.get_relationship(db, lead.creator_id, lead.brand_id)
    return _lead_out(db, lead, event, brand, now, False, rel) | {"recorded": changed}


# --------------------------------------------------------------------------------------------- CRM (Phase 10)
class StageIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    stage: Literal[*CRM_STAGES]
    reason: str | None = Field(default=None, max_length=crm.REASON_MAX)
    contacted_at: datetime | None = None  # only with stage=contacted; creator-reported, within the last 365 days


def _history_out(h) -> dict:
    return {"id": str(h.id), "previous_stage": h.previous_stage, "new_stage": h.new_stage,
            "new_stage_label": crm.STAGE_LABELS[h.new_stage], "actor": h.actor, "change_source": h.change_source,
            "reason": h.reason, "lead_id": str(h.lead_id) if h.lead_id else None, "created_at": h.created_at.isoformat()}


@router.patch("/leads/{lead_id}/status")
def update_stage(lead_id: uuid.UUID, body: StageIn, ctx: Annotated[AuthContext, Depends(require_csrf)],
                 db: DbSession, settings: Annotated[Settings, Depends(get_settings)]) -> dict:
    """Updates the creator-brand relationship (shared by every lead of this brand). Never changes scores,
    recommendation state, feedback or notification timestamps. Same stage -> `changed: false`, no history row."""
    _rate_limit(ctx.user.id, settings)
    profile = _profile(db, ctx.user.id)
    lead, _event, _brand = _owned_lead(db, profile, lead_id)
    contacted_at = body.contacted_at
    if contacted_at is not None and contacted_at.tzinfo is None:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, detail="contacted_at must include a time zone")
    try:
        rel, entry = crm.change_stage(db, profile.id, lead.brand_id, body.stage, lead_id=lead.id, reason=body.reason,
                                      contacted_at=contacted_at)
    except crm.TransitionError as exc:
        db.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    db.commit()
    return {"crm": _crm_out(rel), "changed": entry is not None,
            "history_entry": _history_out(entry) if entry else None,
            "shared_with_leads": len(crm.leads_for_brand(db, profile.id, lead.brand_id))}


@router.get("/leads/{lead_id}/status-history")
def stage_history(lead_id: uuid.UUID, user: CurrentUser, db: DbSession,
                  settings: Annotated[Settings, Depends(get_settings)]) -> dict:
    _rate_limit(user.id, settings)
    profile = _profile(db, user.id)
    lead, _e, _b = _owned_lead(db, profile, lead_id)
    rel = crm.get_relationship(db, profile.id, lead.brand_id)
    items = [_history_out(h) for h in crm.history(db, rel.id, profile.id)] if rel else []
    return {"crm": _crm_out(rel), "items": items}


class NoteIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    content: str = Field(min_length=1, max_length=crm.NOTE_MAX)

    @field_validator("content")
    @classmethod
    def _content(cls, v: str) -> str:
        return crm.clean_note(v)


def _note_out(n: CreatorBrandNote) -> dict:
    return {"id": str(n.id), "content": n.content, "lead_id": str(n.lead_id) if n.lead_id else None,
            "created_at": n.created_at.isoformat(), "updated_at": n.updated_at.isoformat()}


def _owned_note(db: Session, profile: CreatorProfile, lead: Lead, note_id: uuid.UUID) -> CreatorBrandNote:
    rel = crm.get_relationship(db, profile.id, lead.brand_id)
    note = db.get(CreatorBrandNote, note_id, with_for_update=True) if rel else None
    if note is None or note.creator_id != profile.id or note.relationship_id != rel.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Note not found")
    return note


@router.get("/leads/{lead_id}/notes")
def list_notes(lead_id: uuid.UUID, user: CurrentUser, db: DbSession,
               settings: Annotated[Settings, Depends(get_settings)]) -> dict:
    """All private notes about this lead's brand (shared by the brand's leads), newest first."""
    _rate_limit(user.id, settings)
    profile = _profile(db, user.id)
    lead, _e, _b = _owned_lead(db, profile, lead_id)
    rel = crm.get_relationship(db, profile.id, lead.brand_id)
    return {"items": [_note_out(n) for n in crm.notes(db, rel.id, profile.id)] if rel else []}


@router.post("/leads/{lead_id}/notes", status_code=status.HTTP_201_CREATED)
def add_note(lead_id: uuid.UUID, body: NoteIn, ctx: Annotated[AuthContext, Depends(require_csrf)], db: DbSession,
             settings: Annotated[Settings, Depends(get_settings)]) -> dict:
    _rate_limit(ctx.user.id, settings)
    profile = _profile(db, ctx.user.id)
    lead, _e, _b = _owned_lead(db, profile, lead_id)
    rel = crm.ensure_relationship(db, profile.id, lead.brand_id, lock=False)
    note = CreatorBrandNote(relationship_id=rel.id, creator_id=profile.id, lead_id=lead.id, content=body.content)
    db.add(note)
    db.commit()
    db.refresh(note)
    return _note_out(note)


@router.patch("/leads/{lead_id}/notes/{note_id}")
def edit_note(lead_id: uuid.UUID, note_id: uuid.UUID, body: NoteIn,
              ctx: Annotated[AuthContext, Depends(require_csrf)], db: DbSession,
              settings: Annotated[Settings, Depends(get_settings)]) -> dict:
    _rate_limit(ctx.user.id, settings)
    profile = _profile(db, ctx.user.id)
    lead, _e, _b = _owned_lead(db, profile, lead_id)
    note = _owned_note(db, profile, lead, note_id)
    if note.content != body.content:
        note.content = body.content
        note.updated_at = datetime.now(UTC)
    db.commit()
    db.refresh(note)
    return _note_out(note)


@router.delete("/leads/{lead_id}/notes/{note_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_note(lead_id: uuid.UUID, note_id: uuid.UUID, ctx: Annotated[AuthContext, Depends(require_csrf)],
                db: DbSession, settings: Annotated[Settings, Depends(get_settings)]) -> None:
    _rate_limit(ctx.user.id, settings)
    profile = _profile(db, ctx.user.id)
    lead, _e, _b = _owned_lead(db, profile, lead_id)
    db.delete(_owned_note(db, profile, lead, note_id))
    db.commit()
