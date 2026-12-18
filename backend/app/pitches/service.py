"""Pitch generation lifecycle. Three short phases so NO database transaction is held during inference:
  1. claim    (transaction): lock/create the lead's pitch row, reject duplicates and un-confirmed replacement of
              creator edits, mark it `generating` with a fresh token, build the context. Commit.
  2. infer    (no transaction): local model with bounded total time and attempts, validated output; or the template.
  3. finish   (transaction): store the result only if the token still matches (a stale finisher cannot overwrite
              anything), bump the revision. On failure the existing draft is kept and the attempt is marked failed.
Generation only ever happens on an explicit POST; nothing here touches CRM state."""

from __future__ import annotations

import logging
import threading
import time
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from functools import lru_cache

from sqlalchemy import case, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.agents.llm.base import LLMError, LLMProvider
from app.config import Settings
from app.models import Pitch
from app.pitches import template
from app.pitches.context import grounding
from app.pitches.prompt import PROMPT_VERSION, InvalidOutput, PitchDraft, build_request, validate_output

logger = logging.getLogger("app.pitches")

ERROR_MESSAGES = {
    "model_unavailable": "The local model could not be reached.",
    "model_timeout": "The local model took too long.",
    "model_error": "The local model returned an error.",
    "invalid_structure": "The model did not return a usable draft.",
    "ungrounded_link_or_address": "The model added a link or address that is not in your data.",
    "unsupported_claim": "The model made a claim your data does not support.",
    "ungrounded_number": "The model used a number your data does not support.",
    "llm_disabled": "Local AI drafting is not enabled.",
    "internal_error": "Draft generation failed unexpectedly.",
}


class PitchError(Exception):
    def __init__(self, status_code: int, code: str, message: str, **extra) -> None:
        super().__init__(code)
        self.status_code, self.code, self.message, self.extra = status_code, code, message, extra


@dataclass
class Claim:
    pitch_id: uuid.UUID
    token: uuid.UUID
    had_draft: bool


@dataclass
class Result:
    draft: PitchDraft
    method: str  # llm | template
    provider: str
    model: str | None
    prompt_version: str
    fallback_reason: str | None = None


class GenerationFailed(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


_slots: threading.BoundedSemaphore | None = None
_slots_lock = threading.Lock()


def slots(settings: Settings) -> threading.BoundedSemaphore:
    global _slots
    with _slots_lock:
        if _slots is None:
            _slots = threading.BoundedSemaphore(settings.pitch_max_concurrent)
        return _slots


@lru_cache
def _ollama(base_url: str, model: str, num_ctx: int):
    from app.agents.llm.ollama import OllamaProvider
    return OllamaProvider(base_url, model, num_ctx=num_ctx, keep_alive="5m", timeout=30)


def get_provider(settings: Settings) -> LLMProvider | None:
    if settings.pitch_llm_provider == "disabled":
        return None
    return _ollama(settings.ollama_base_url, settings.ollama_model, settings.ollama_num_ctx)


def is_stale(p: Pitch, settings: Settings, now: datetime) -> bool:
    return (p.generation_status == "generating" and p.generation_started_at is not None
            and p.generation_started_at < now - timedelta(seconds=settings.pitch_stale_seconds))


# ----------------------------------------------------------------------------------------------- phase 1
def claim(db: Session, user_id: uuid.UUID, creator_id: uuid.UUID, lead_id: uuid.UUID, *, confirm_replace: bool,
          settings: Settings, now: datetime) -> Claim:
    db.execute(insert(Pitch).values(id=uuid.uuid4(), user_id=user_id, creator_id=creator_id, lead_id=lead_id,
                                    generation_status="failed", error_code="not_started")
               .on_conflict_do_nothing(constraint="uq_pitches_lead"))
    p = db.scalar(select(Pitch).where(Pitch.lead_id == lead_id, Pitch.user_id == user_id).with_for_update())
    assert p is not None
    if p.generation_status == "generating" and not is_stale(p, settings, now):
        raise PitchError(409, "generation_in_progress", "A draft is already being generated for this opportunity.")
    if p.subject is not None and p.creator_edited and not confirm_replace:
        raise PitchError(409, "confirm_replace_edited_draft",
                         "This draft contains your edits. Confirm to replace it with a new draft.",
                         revision=p.revision)
    token = uuid.uuid4()
    p.generation_status, p.generation_token, p.generation_started_at, p.error_code = "generating", token, now, None
    db.commit()
    return Claim(p.id, token, p.subject is not None)


def release_claim_on_error(db: Session, c: Claim, code: str) -> None:
    """Failure path that must never leave a row stuck in `generating` (e.g. context building raised)."""
    db.rollback()
    db.execute(update(Pitch).where(Pitch.id == c.pitch_id, Pitch.generation_token == c.token)
               .values(generation_status="failed", error_code=code, generation_token=None))
    db.commit()


# ----------------------------------------------------------------------------------------------- phase 2
def infer(provider: LLMProvider | None, ctx: dict, settings: Settings, *, method: str, had_draft: bool,
          clock=time.monotonic) -> Result:
    if method == "template":
        return Result(template.render(ctx), "template", "template", None, template.TEMPLATE_VERSION,
                      "chosen_by_creator")
    code = "llm_disabled"
    if provider is not None:
        deadline = clock() + settings.pitch_llm_timeout_seconds
        for attempt in range(settings.pitch_llm_max_attempts):
            remaining = deadline - clock()
            if remaining <= 1:
                code = "model_timeout"
                break
            req = build_request(ctx, max_output_tokens=settings.pitch_max_output_tokens, timeout_seconds=remaining,
                                temperature=0.2 if attempt else 0.0, constrained=settings.pitch_constrained_output)
            try:
                resp = provider.complete(req)
                draft = validate_output(resp.content, ctx)
                return Result(draft, "llm", provider.name, provider.model, PROMPT_VERSION)
            except InvalidOutput as exc:
                code = exc.code
            except LLMError as exc:
                code = "model_timeout" if "timed out" in exc.message else (
                    "model_unavailable" if exc.transient else "model_error")
                if not exc.transient:
                    break
            except Exception as exc:  # noqa: BLE001 - a provider bug must not break the request
                logger.error("pitch.infer.error type=%s", type(exc).__name__)
                code = "internal_error"
                break
            if code == "model_unavailable":  # unreachable server: retrying within the same request will not help
                break
    if had_draft:
        raise GenerationFailed(code)  # keep the existing draft; never swap it for a template unasked
    return Result(template.render(ctx), "template", "template", None, template.TEMPLATE_VERSION, code)


# ----------------------------------------------------------------------------------------------- phase 3
def finish_success(db: Session, c: Claim, r: Result, ctx: dict, now: datetime) -> Pitch:
    row = db.execute(update(Pitch).where(Pitch.id == c.pitch_id, Pitch.generation_token == c.token).values(
        subject=r.draft.subject, body=r.draft.body, generation_status="succeeded", generation_method=r.method,
        provider=r.provider, model=r.model, prompt_version=r.prompt_version, fallback_reason=r.fallback_reason,
        error_code=None, revision=case((Pitch.subject.is_(None), 1), else_=Pitch.revision + 1), creator_edited=False, edited_at=None, generated_at=now,
        generation_token=None, grounding=grounding(ctx), updated_at=now).returning(Pitch)).scalar_one_or_none()
    if row is None:
        db.rollback()
        raise PitchError(409, "generation_superseded", "This draft changed while it was being generated; reload it.")
    db.commit()
    return row


def finish_failure(db: Session, c: Claim, code: str, now: datetime) -> Pitch | None:
    row = db.execute(update(Pitch).where(Pitch.id == c.pitch_id, Pitch.generation_token == c.token).values(
        generation_status="failed", error_code=code, generation_token=None, updated_at=now)
        .returning(Pitch)).scalar_one_or_none()
    db.commit()
    return row
