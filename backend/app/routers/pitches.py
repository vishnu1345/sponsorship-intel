"""Personalized pitch drafts (Phase 12). Private and tenant-owned: ownership is the authenticated user's creator
profile (leads) / user id (pitches); another creator's lead or pitch answers 404. A draft is text for the creator to
review and send THEMSELVES: nothing is sent, and no CRM state changes.

    GET   /creators/me/leads/{lead_id}/draft            current draft + generation status (never generates)
    POST  /creators/me/leads/{lead_id}/draft/generate   explicit generate / regenerate (CSRF)
    PATCH /pitches/{pitch_id}                           save edits with revision check (CSRF)
Errors carry {"detail": {"code", "message"}}: 409 generation_in_progress | confirm_replace_edited_draft |
revision_conflict | generation_superseded, 429 rate limit / busy, 502 generation_failed (existing draft kept).
"""

from __future__ import annotations

import re
import uuid
from datetime import UTC, datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import select

from app.config import Settings, get_settings
from app.deps import AuthContext, CurrentUser, DbSession, require_csrf
from app.models import Pitch
from app.pitches import service
from app.pitches.context import build_context
from app.pitches.service import PitchError
from app.rate_limit import limiter
from app.routers.leads import _brand_detail, _evidence, _owned_lead, _profile

router = APIRouter(tags=["pitches"])
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
REVIEW_NOTE = ("Review every factual claim before you use this draft. The platform does not send email or contact "
               "brands: you send it yourself, and generating a draft does not change your CRM stage.")
METHOD_LABELS = {"llm": "AI-generated (local model)", "template": "Template-generated (no AI model was used)"}


def get_provider(settings: Annotated[Settings, Depends(get_settings)]):
    """Overridable in tests. None = local inference disabled."""
    return service.get_provider(settings)


def _err(e: PitchError) -> HTTPException:
    return HTTPException(e.status_code, detail={"code": e.code, "message": e.message, **e.extra})


def _limit_reads(user_id: uuid.UUID, settings: Settings) -> None:
    if settings.leads_rate_limit_max == 0:
        return
    retry = limiter.hit(f"leads|{user_id}", settings.leads_rate_limit_max, settings.leads_rate_limit_window_seconds)
    if retry is not None:
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, detail="Too many requests. Try again later.",
                            headers={"Retry-After": str(retry)})


def _pitch_out(p: Pitch, settings: Settings, now: datetime) -> dict:
    gen = "failed" if service.is_stale(p, settings, now) else p.generation_status
    code = "generation_abandoned" if service.is_stale(p, settings, now) else p.error_code
    has_draft = p.subject is not None
    return {
        "id": str(p.id), "lead_id": str(p.lead_id), "has_draft": has_draft, "subject": p.subject, "body": p.body,
        "generation_status": gen, "generation_method": p.generation_method,
        "method_label": METHOD_LABELS.get(p.generation_method or ""),
        "provider": p.provider, "model": p.model, "prompt_version": p.prompt_version,
        "fallback_reason": p.fallback_reason,
        "fallback_message": service.ERROR_MESSAGES.get(p.fallback_reason or "") if p.fallback_reason else None,
        "error_code": code if gen == "failed" and code != "not_started" else None,
        "error_message": (service.ERROR_MESSAGES.get(code or "", "Draft generation failed.")
                          if gen == "failed" and code != "not_started" else None),
        "draft_kept": bool(gen == "failed" and has_draft),
        "revision": p.revision, "creator_edited": p.creator_edited,
        "generated_at": p.generated_at.isoformat() if p.generated_at else None,
        "edited_at": p.edited_at.isoformat() if p.edited_at else None, "updated_at": p.updated_at.isoformat(),
        "grounding": p.grounding, "review_note": REVIEW_NOTE,
    }


@router.get("/creators/me/leads/{lead_id}/draft")
def get_draft(lead_id: uuid.UUID, user: CurrentUser, db: DbSession,
              settings: Annotated[Settings, Depends(get_settings)]) -> dict:
    """Read-only: never starts a generation."""
    _limit_reads(user.id, settings)
    profile = _profile(db, user.id)
    _owned_lead(db, profile, lead_id)  # 404 for anyone else's lead
    p = db.scalar(select(Pitch).where(Pitch.lead_id == lead_id, Pitch.user_id == user.id))
    return {"draft": _pitch_out(p, settings, datetime.now(UTC)) if p is not None and
            (p.subject is not None or p.generation_status == "generating" or p.error_code not in (None, "not_started"))
            else None, "ai_drafting": settings.pitch_llm_provider != "disabled", "review_note": REVIEW_NOTE}


class GenerateIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    confirm_replace: bool = False  # required to replace a draft that contains the creator's edits
    method: Literal["auto", "template"] = "auto"  # `template`: skip the model on purpose


@router.post("/creators/me/leads/{lead_id}/draft/generate")
def generate_draft(lead_id: uuid.UUID, body: GenerateIn, ctx: Annotated[AuthContext, Depends(require_csrf)],
                   db: DbSession, settings: Annotated[Settings, Depends(get_settings)],
                   provider: Annotated[object, Depends(get_provider)]) -> dict:
    user = ctx.user
    profile = _profile(db, user.id)
    lead, event, brand = _owned_lead(db, profile, lead_id)
    if settings.pitch_rate_limit_max:
        retry = limiter.hit(f"pitch-gen|{user.id}", settings.pitch_rate_limit_max, settings.pitch_rate_limit_window_seconds)
        if retry is not None:
            raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, detail={
                "code": "rate_limited", "message": "Too many drafts requested. Try again later."},
                headers={"Retry-After": str(retry)})
    sem = service.slots(settings)
    if not sem.acquire(blocking=False):
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, detail={
            "code": "busy", "message": "Draft generation is busy. Try again in a moment."}, headers={"Retry-After": "10"})
    try:
        try:
            claim = service.claim(db, user.id, profile.id, lead.id, confirm_replace=body.confirm_replace,
                                  settings=settings, now=datetime.now(UTC))
        except PitchError as e:
            db.rollback()
            raise _err(e) from None
        try:  # transaction is closed (committed) from here on: inference holds no database locks
            pitch_ctx = build_context(db, lead, event, brand, profile, _brand_detail(db, brand), _evidence(db, event.id))
            db.rollback()  # end the read-only transaction before the model call
        except Exception:
            service.release_claim_on_error(db, claim, "internal_error")
            raise
        try:
            result = service.infer(provider, pitch_ctx, settings, method=body.method, had_draft=claim.had_draft)
        except service.GenerationFailed as f:
            row = service.finish_failure(db, claim, f.code, datetime.now(UTC))
            raise HTTPException(status.HTTP_502_BAD_GATEWAY, detail={
                "code": "generation_failed", "message": service.ERROR_MESSAGES.get(f.code, "Draft generation failed.")
                + " Your existing draft was kept.", "draft": _pitch_out(row, settings, datetime.now(UTC)) if row else None},
            ) from None
        except Exception:
            service.release_claim_on_error(db, claim, "internal_error")
            raise
        try:
            row = service.finish_success(db, claim, result, pitch_ctx, datetime.now(UTC))
        except PitchError as e:
            raise _err(e) from None
        return {"draft": _pitch_out(row, settings, datetime.now(UTC))}
    finally:
        sem.release()


class PitchPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    subject: str = Field(min_length=1, max_length=200)
    body: str = Field(min_length=1, max_length=4000)
    revision: int = Field(ge=1)  # the revision the creator was editing; stale edits are rejected

    @field_validator("subject")
    @classmethod
    def _subject(cls, v: str) -> str:
        v = " ".join(v.split())
        if not v or _CONTROL.search(v):
            raise ValueError("subject must be one line of plain text")
        return v

    @field_validator("body")
    @classmethod
    def _body(cls, v: str) -> str:
        v = v.replace("\r\n", "\n").strip()
        if not v or _CONTROL.search(v):
            raise ValueError("body must be plain text")
        return v


@router.patch("/pitches/{pitch_id}")
def patch_pitch(pitch_id: uuid.UUID, body: PitchPatch, ctx: Annotated[AuthContext, Depends(require_csrf)],
                db: DbSession, settings: Annotated[Settings, Depends(get_settings)]) -> dict:
    user = ctx.user
    _limit_reads(user.id, settings)
    now = datetime.now(UTC)
    p = db.scalar(select(Pitch).where(Pitch.id == pitch_id, Pitch.user_id == user.id).with_for_update())
    if p is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail={"code": "not_found", "message": "Draft not found"})
    if p.subject is None:
        raise HTTPException(status.HTTP_409_CONFLICT, detail={"code": "no_draft", "message": "There is no draft to edit yet."})
    if p.generation_status == "generating" and not service.is_stale(p, settings, now):
        raise HTTPException(status.HTTP_409_CONFLICT, detail={
            "code": "generation_in_progress", "message": "A new draft is being generated. Wait for it to finish."})
    if body.revision != p.revision:
        raise HTTPException(status.HTTP_409_CONFLICT, detail={
            "code": "revision_conflict", "current_revision": p.revision,
            "message": "This draft changed since you opened it. Reload to see the latest version.",
            "draft": _pitch_out(p, settings, now)})
    if body.subject != p.subject or body.body != p.body:
        p.subject, p.body, p.creator_edited = body.subject, body.body, True
        p.revision, p.edited_at, p.updated_at = p.revision + 1, now, now
        p.generation_token = None  # a late stale generation cannot overwrite this edit
        if p.generation_status == "generating":
            p.generation_status, p.error_code = "failed", "generation_abandoned"
        db.commit()
    return {"draft": _pitch_out(p, settings, now)}
