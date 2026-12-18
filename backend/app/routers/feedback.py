"""Creator feedback and opportunity outcomes (Phase 13). Private, tenant-owned (ownership = the lead's creator; anyone
else's lead answers 404), CSRF on writes, rate limited like the other lead endpoints.

    GET /creators/me/leads/{lead_id}/feedback            current relevance + outcome, history, options, optional prompt
    PUT /creators/me/leads/{lead_id}/feedback/relevance  {value: relevant|not_relevant|unsure|null, reasons[], note}
    PUT /creators/me/leads/{lead_id}/feedback/outcome    {value: <outcome>, reasons[], note}
PUT sets the current value and appends history; an identical resubmission answers `recorded: false`. Neither the CRM stage,
the score, the lead status nor notification state is touched."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, ConfigDict, Field

from app import crm, feedback
from app.config import Settings, get_settings
from app.deps import AuthContext, CurrentUser, DbSession, require_csrf
from app.models import FEEDBACK_REASONS, OPPORTUNITY_OUTCOMES, RELEVANCE_FEEDBACK
from app.routers.leads import _owned_lead, _profile, _rate_limit

router = APIRouter(prefix="/creators/me", tags=["feedback"])

Reason = Literal[*FEEDBACK_REASONS]


class RelevanceIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    value: Literal[*RELEVANCE_FEEDBACK] | None  # null clears
    reasons: list[Reason] = Field(default_factory=list, max_length=feedback.MAX_REASONS * 2)
    note: str | None = Field(default=None, max_length=feedback.NOTE_MAX * 2)


class OutcomeIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    value: Literal[*OPPORTUNITY_OUTCOMES]
    reasons: list[Reason] = Field(default_factory=list, max_length=feedback.MAX_REASONS * 2)
    note: str | None = Field(default=None, max_length=feedback.NOTE_MAX * 2)


def _out(db, lead, brand, now, recorded: bool | None = None) -> dict:
    rel = crm.get_relationship(db, lead.creator_id, lead.brand_id)
    out = feedback.view(db, lead, rel, brand.name, now)
    out["lead_id"] = str(lead.id)
    return out | ({} if recorded is None else {"recorded": recorded})


@router.get("/leads/{lead_id}/feedback")
def get_feedback(lead_id: uuid.UUID, user: CurrentUser, db: DbSession,
                 settings: Annotated[Settings, Depends(get_settings)]) -> dict:
    _rate_limit(user.id, settings)
    lead, _event, brand = _owned_lead(db, _profile(db, user.id), lead_id)
    return _out(db, lead, brand, datetime.now(UTC))


def _write(lead_id: uuid.UUID, ctx: AuthContext, db, settings: Settings, apply) -> dict:
    _rate_limit(ctx.user.id, settings)
    lead, _event, brand = _owned_lead(db, _profile(db, ctx.user.id), lead_id, lock=True)  # row lock: double submits serialize
    now = datetime.now(UTC)
    rel = crm.get_relationship(db, lead.creator_id, lead.brand_id)
    try:
        recorded = apply(lead, rel, now)
    except feedback.FeedbackError as e:
        db.rollback()
        raise HTTPException(422, detail=str(e)) from None
    db.commit()
    db.refresh(lead)
    return _out(db, lead, brand, now, recorded)


@router.put("/leads/{lead_id}/feedback/relevance")
def put_relevance(lead_id: uuid.UUID, body: RelevanceIn, ctx: Annotated[AuthContext, Depends(require_csrf)], db: DbSession,
                  settings: Annotated[Settings, Depends(get_settings)]) -> dict:
    return _write(lead_id, ctx, db, settings,
                  lambda lead, rel, now: feedback.set_relevance(db, lead, rel, body.value, body.reasons, body.note, now))


@router.put("/leads/{lead_id}/feedback/outcome")
def put_outcome(lead_id: uuid.UUID, body: OutcomeIn, ctx: Annotated[AuthContext, Depends(require_csrf)], db: DbSession,
                settings: Annotated[Settings, Depends(get_settings)]) -> dict:
    return _write(lead_id, ctx, db, settings,
                  lambda lead, rel, now: feedback.set_outcome(db, lead, rel, body.value, body.reasons, body.note, now))
