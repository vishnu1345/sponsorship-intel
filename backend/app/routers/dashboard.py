"""Creator dashboard and relationship overview (Phase 14): read-only aggregates over the caller's own data. Nothing here
is estimated or invented; each metric is a count with a stated definition (returned with the value so the UI never
re-defines it). Outcomes and contacts are CREATOR-REPORTED.

    GET /creators/me/dashboard        metrics, top opportunities, recent notifications, CRM summary
    GET /creators/me/relationships    the creator's CRM relationships (the existing CRM, listed), by stage, paginated
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query
from sqlalchemy import func, select

from app import crm
from app.config import Settings, get_settings
from app.deps import CurrentUser, DbSession
from app.models import CRM_STAGES, Brand, CreatorBrandNote, CreatorBrandRelationship, Event, Lead, Notification
from app.routers.leads import _lead_out, _profile, _rate_limit
from app.routers.notifications import _notification_out

router = APIRouter(prefix="/creators/me", tags=["dashboard"])

HIGH_SCORE = 70.0
NEW_DAYS = 7
FOLLOW_UP_DAYS = 14
OPEN = ("active", "saved")
DEFINITIONS = {
    "new_this_week": f"Open opportunities (active or saved) first matched to you in the last {NEW_DAYS} days.",
    "high_scoring": f"Open opportunities with a ranking score of {HIGH_SCORE:.0f} or more (a ranking indicator, not a probability).",
    "brands_contacted": "Brands where you recorded that you reached out (your own report; the platform sends nothing).",
    "deals_secured": "Opportunities where you reported the outcome \"Deal secured\" (your own report, not verified).",
    "unread": "Open opportunities you have not opened yet.",
}


@router.get("/dashboard")
def dashboard(user: CurrentUser, db: DbSession, settings: Annotated[Settings, Depends(get_settings)]) -> dict:
    _rate_limit(user.id, settings)
    profile = _profile(db, user.id)
    now = datetime.now(UTC)
    mine = Lead.creator_id == profile.id
    count = lambda *w: db.scalar(select(func.count()).select_from(Lead).where(mine, *w)) or 0  # noqa: E731
    metrics = {
        "new_this_week": count(Lead.status.in_(OPEN), Lead.first_matched_at >= now - timedelta(days=NEW_DAYS)),
        "high_scoring": count(Lead.status.in_(OPEN), Lead.score >= HIGH_SCORE),
        "brands_contacted": db.scalar(select(func.count()).select_from(CreatorBrandRelationship).where(
            CreatorBrandRelationship.creator_id == profile.id, CreatorBrandRelationship.first_contacted_at.is_not(None))) or 0,
        "deals_secured": count(Lead.outcome == "deal_secured"),
        "unread": count(Lead.status.in_(OPEN), Lead.read_at.is_(None)),
    }
    top = db.execute(select(Lead, Event, Brand, CreatorBrandRelationship).join(Event, Event.id == Lead.event_id)
                     .join(Brand, Brand.id == Lead.brand_id)
                     .outerjoin(CreatorBrandRelationship, (CreatorBrandRelationship.creator_id == Lead.creator_id)
                                & (CreatorBrandRelationship.brand_id == Lead.brand_id))
                     .where(mine, Lead.status.in_(OPEN)).order_by(Lead.score.desc(), Lead.id).limit(5)).all()
    notes = db.scalars(select(Notification).where(Notification.user_id == user.id)
                       .order_by(Notification.created_at.desc(), Notification.id).limit(5)).all()
    unread_notes = db.scalar(select(func.count()).select_from(Notification).where(
        Notification.user_id == user.id, Notification.read_at.is_(None))) or 0
    stages = dict(db.execute(select(CreatorBrandRelationship.crm_stage, func.count()).where(
        CreatorBrandRelationship.creator_id == profile.id).group_by(CreatorBrandRelationship.crm_stage)).all())
    follow = db.execute(select(CreatorBrandRelationship, Brand).join(Brand, Brand.id == CreatorBrandRelationship.brand_id).where(
        CreatorBrandRelationship.creator_id == profile.id,
        CreatorBrandRelationship.crm_stage.in_(("contacted", "awaiting_reply")),
        CreatorBrandRelationship.last_contacted_at <= now - timedelta(days=FOLLOW_UP_DAYS))
        .order_by(CreatorBrandRelationship.last_contacted_at).limit(5)).all()
    follow_ids = {}
    for rel, brand in follow:  # best open lead of the brand, to link to
        lid = db.scalar(select(Lead.id).where(mine, Lead.brand_id == brand.id).order_by(Lead.score.desc()).limit(1))
        follow_ids[rel.id] = lid
    return {
        "metrics": metrics, "definitions": DEFINITIONS, "high_score_threshold": HIGH_SCORE,
        "top_opportunities": [_lead_out(db, lead, ev, br, now, False, rel) for lead, ev, br, rel in top],
        "recent_notifications": [_notification_out(n) for n in notes], "unread_notifications": unread_notes,
        "crm": {"by_stage": {s: stages.get(s, 0) for s in CRM_STAGES if s != "new" or stages.get(s)},
                "stage_labels": crm.STAGE_LABELS, "follow_up_days": FOLLOW_UP_DAYS,
                "follow_ups": [{"brand": brand.name, "stage": rel.crm_stage, "stage_label": crm.STAGE_LABELS[rel.crm_stage],
                                "last_contacted_at": rel.last_contacted_at.isoformat(),
                                "days_since": (now - rel.last_contacted_at).days,
                                "lead_id": str(follow_ids[rel.id]) if follow_ids[rel.id] else None}
                               for rel, brand in follow]},
    }


@router.get("/relationships")
def relationships(user: CurrentUser, db: DbSession, settings: Annotated[Settings, Depends(get_settings)],
                  page: Annotated[int, Query(ge=1, le=10_000)] = 1, page_size: Annotated[int, Query(ge=1, le=50)] = 20,
                  stage: Annotated[Literal[*CRM_STAGES] | None, Query()] = None) -> dict:
    _rate_limit(user.id, settings)
    profile = _profile(db, user.id)
    cond = [CreatorBrandRelationship.creator_id == profile.id]
    if stage:
        cond.append(CreatorBrandRelationship.crm_stage == stage)
    total = db.scalar(select(func.count()).select_from(CreatorBrandRelationship).where(*cond)) or 0
    rows = db.execute(select(CreatorBrandRelationship, Brand).join(Brand, Brand.id == CreatorBrandRelationship.brand_id)
                      .where(*cond).order_by(CreatorBrandRelationship.updated_at.desc(), CreatorBrandRelationship.id)
                      .offset((page - 1) * page_size).limit(page_size)).all()
    items = []
    for rel, brand in rows:
        leads = db.execute(select(Lead.id, Lead.score, Lead.outcome).where(
            Lead.creator_id == profile.id, Lead.brand_id == brand.id).order_by(Lead.score.desc(), Lead.id)).all()
        outcomes = [o for _i, _s, o in leads if o]
        items.append({
            "relationship_id": str(rel.id), "brand": {"id": str(brand.id), "name": brand.name, "logo_url": brand.logo_url},
            "stage": rel.crm_stage, "stage_label": crm.STAGE_LABELS[rel.crm_stage],
            "first_contacted_at": rel.first_contacted_at.isoformat() if rel.first_contacted_at else None,
            "last_contacted_at": rel.last_contacted_at.isoformat() if rel.last_contacted_at else None,
            "updated_at": rel.updated_at.isoformat(), "opportunity_count": len(leads),
            "best_lead_id": str(leads[0][0]) if leads else None, "outcomes": sorted(set(outcomes)),
            "note_count": db.scalar(select(func.count()).select_from(CreatorBrandNote).where(
                CreatorBrandNote.relationship_id == rel.id, CreatorBrandNote.creator_id == profile.id)) or 0,
        })
    return {"items": items, "total": total, "page": page, "page_size": page_size,
            "stage_labels": crm.STAGE_LABELS,
            "note": "Your private pipeline per brand. Stages and outcomes are recorded by you; the platform sends nothing."}
