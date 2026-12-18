"""Creator feedback and outcomes (Phase 13), layered on the Phase 9 lead feedback and the Phase 10 CRM.

Two SEPARATE concepts, never derived from each other and never from CRM state:
  relevance  was the RECOMMENDATION good for me?   relevant | not_relevant | unsure   (leads.relevance_feedback)
  outcome    what happened with the OPPORTUNITY?   not_pursued | awaiting_response | ... (leads.outcome)
Current values live on the lead; every change appends a `lead_feedback` row (kind relevance|outcome) with structured
reasons, a PRIVATE note and a snapshot of the recommendation as the creator saw it (score, tier, scoring version, breakdown,
lead status, CRM stage). Identical resubmissions record nothing. Outcomes are always `creator_reported`: the platform
verifies nothing in this phase (`platform_verified` exists only so that a future verified source stays distinguishable).
Nothing here changes CRM stages, scores, lead status or notification state, and nothing is learned from it yet."""

from __future__ import annotations

import re
import uuid
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import FEEDBACK_REASONS, OPPORTUNITY_OUTCOMES, RELEVANCE_FEEDBACK, CreatorBrandRelationship, Lead, LeadFeedback

NOTE_MAX = 1000
MAX_REASONS = 4
HISTORY_LIMIT = 50
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")

RELEVANCE_LABELS = {"relevant": "Relevant to me", "not_relevant": "Not relevant", "unsure": "Not sure"}
OUTCOME_LABELS = {
    "not_pursued": "I decided not to pursue this",
    "awaiting_response": "Waiting for a response",
    "no_response": "No response from the brand",
    "brand_declined": "The brand declined",
    "positive_response": "Positive response from the brand",
    "deal_secured": "Deal secured",
    "other": "Other",
}
OUTCOME_HINTS = {
    "not_pursued": "Your own decision: the brand was not involved.",
    "brand_declined": "The brand said no (this is different from you choosing not to pursue it).",
    "no_response": "You reached out and heard nothing back.",
}
REASON_LABELS = {
    "niche_mismatch": "Doesn't fit my niche", "audience_mismatch": "Doesn't fit my audience",
    "outdated_opportunity": "Outdated or expired", "incorrect_brand_information": "Incorrect brand information",
    "unsuitable_contact": "Contact wasn't suitable", "budget_mismatch": "Budget didn't match", "other": "Other",
}
SOURCE_LABELS = {"creator_reported": "Reported by you (not verified by the platform)",
                 "platform_verified": "Verified by the platform"}
NO_REASON_VALUES = {"relevance": {"relevant"}, "outcome": {"positive_response", "deal_secured"}}


class FeedbackError(ValueError):
    pass


def clean_note(note: str | None) -> str | None:
    if note is None:
        return None
    note = note.replace("\r\n", "\n").strip()
    if not note:
        return None
    if len(note) > NOTE_MAX or _CONTROL.search(note):
        raise FeedbackError("note must be plain text of at most 1000 characters")
    return note


def clean_reasons(kind: str, value: str | None, reasons: list[str]) -> list[str]:
    out = sorted(set(reasons), key=FEEDBACK_REASONS.index) if all(r in FEEDBACK_REASONS for r in reasons) else None
    if out is None:
        raise FeedbackError("unknown reason code")
    if len(out) > MAX_REASONS:
        raise FeedbackError(f"at most {MAX_REASONS} reasons")
    if out and (value is None or value in NO_REASON_VALUES[kind]):
        raise FeedbackError("reasons do not apply to this value")
    return out


def snapshot(lead: Lead, rel: CreatorBrandRelationship | None) -> dict:
    """The recommendation as the creator saw it at feedback time (the lead row is re-scored by later runs)."""
    return {"score": float(lead.score), "intent_score": float(lead.intent_score),
            "compatibility_score": float(lead.compatibility_score), "freshness_score": float(lead.freshness_score),
            "tier": lead.tier, "scoring_version": lead.scoring_version, "score_breakdown": lead.score_breakdown,
            "lead_status": lead.status, "crm_stage": rel.crm_stage if rel else "new",
            "last_scored_at": lead.last_scored_at.isoformat(), "last_notified_at":
            lead.last_notified_at.isoformat() if lead.last_notified_at else None}


def latest(db: Session, lead_id: uuid.UUID, creator_id: uuid.UUID, kind: str) -> LeadFeedback | None:
    return db.scalar(select(LeadFeedback).where(LeadFeedback.lead_id == lead_id, LeadFeedback.creator_id == creator_id,
                                                LeadFeedback.kind == kind)
                     .order_by(LeadFeedback.created_at.desc(), LeadFeedback.id.desc()).limit(1))


def _same(cur: LeadFeedback | None, value: str | None, reasons: list[str], note: str | None, with_details: bool,
          current_value: str | None) -> bool:
    if value != current_value:
        return False
    if not with_details or cur is None:
        return True  # value-only request (legacy endpoint): details are left as they are
    return cur.value == value and list(cur.reason_codes) == reasons and cur.note == note


def set_relevance(db: Session, lead: Lead, rel: CreatorBrandRelationship | None, value: str | None,
                  reasons: list[str], note: str | None, now: datetime, *, with_details: bool = True) -> bool:
    """`value=None` clears the relevance feedback. The caller holds the lead row lock (serializes double submits)."""
    if value is not None and value not in RELEVANCE_FEEDBACK:
        raise FeedbackError("unknown relevance value")
    reasons = clean_reasons("relevance", value, reasons) if with_details else []
    note = clean_note(note) if with_details else None
    cur = latest(db, lead.id, lead.creator_id, "relevance")
    if _same(cur, value, reasons, note, with_details, lead.relevance_feedback):
        return False
    lead.relevance_feedback, lead.feedback_at = value, now
    db.add(LeadFeedback(lead_id=lead.id, creator_id=lead.creator_id, action=value or "clear_relevance", kind="relevance",
                        value=value, reason_codes=reasons, note=note, source="creator_reported",
                        score_snapshot=snapshot(lead, rel), created_at=now))
    return True


def set_outcome(db: Session, lead: Lead, rel: CreatorBrandRelationship | None, value: str, reasons: list[str],
                note: str | None, now: datetime) -> bool:
    if value not in OPPORTUNITY_OUTCOMES:
        raise FeedbackError("unknown outcome")
    reasons = clean_reasons("outcome", value, reasons)
    note = clean_note(note)
    cur = latest(db, lead.id, lead.creator_id, "outcome")
    if _same(cur, value, reasons, note, True, lead.outcome):
        return False
    lead.outcome, lead.outcome_at = value, now
    db.add(LeadFeedback(lead_id=lead.id, creator_id=lead.creator_id, action="set_outcome", kind="outcome", value=value,
                        reason_codes=reasons, note=note, source="creator_reported", score_snapshot=snapshot(lead, rel),
                        created_at=now))
    return True


# ------------------------------------------------------------------------------------------------ presentation
def _row_out(r: LeadFeedback, with_snapshot: bool = False) -> dict:
    labels = RELEVANCE_LABELS if r.kind == "relevance" else OUTCOME_LABELS
    out = {"id": str(r.id), "kind": r.kind, "value": r.value, "label": labels.get(r.value or "", "Cleared"),
           "reasons": list(r.reason_codes), "note": r.note, "source": r.source, "source_label": SOURCE_LABELS[r.source],
           "created_at": r.created_at.isoformat()}
    if with_snapshot:
        s = r.score_snapshot or {}
        out["recommendation_at_the_time"] = ({"score": s.get("score"), "tier": s.get("tier"),
                                              "scoring_version": s.get("scoring_version"),
                                              "crm_stage": s.get("crm_stage")} if s else None)
    return out


def prompt_for(lead: Lead, rel: CreatorBrandRelationship | None, brand_name: str, now: datetime) -> dict | None:
    """At most one gentle, dismissible suggestion from CRM stage and elapsed time. Computed on read: no scheduler,
    no notification, nothing forced."""
    stage = rel.crm_stage if rel else "new"
    if stage in ("contacted", "awaiting_reply") and rel and rel.last_contacted_at and lead.outcome in (None, "awaiting_response"):
        days = (now - rel.last_contacted_at).days
        if days >= 14:
            return {"kind": "outcome_followup", "suggested_outcome": "no_response",
                    "text": f"You reported contacting {brand_name} {days} days ago. How did it go?"}
    if stage == "not_interested" and lead.outcome is None:
        return {"kind": "outcome_clarify", "suggested_outcome": None,
                "text": "You marked this as not interested. Did the brand decline, or did you decide not to pursue it?"}
    if stage == "interested" and lead.outcome is None:
        return {"kind": "outcome_interest", "suggested_outcome": "positive_response",
                "text": f"{brand_name} showed interest. Record the outcome when you know more."}
    if lead.relevance_feedback is None and (now - lead.first_matched_at).days >= 3:
        return {"kind": "relevance", "suggested_outcome": None, "text": "Was this recommendation relevant to you?"}
    return None


def options() -> dict:
    return {"relevance": [{"value": v, "label": RELEVANCE_LABELS[v]} for v in RELEVANCE_FEEDBACK],
            "outcomes": [{"value": v, "label": OUTCOME_LABELS[v], "hint": OUTCOME_HINTS.get(v),
                          "allows_reasons": v not in NO_REASON_VALUES["outcome"]} for v in OPPORTUNITY_OUTCOMES],
            "reasons": [{"value": v, "label": REASON_LABELS[v]} for v in FEEDBACK_REASONS],
            "max_reasons": MAX_REASONS, "note_max": NOTE_MAX}


def view(db: Session, lead: Lead, rel: CreatorBrandRelationship | None, brand_name: str, now: datetime) -> dict:
    cur_rel, cur_out = latest(db, lead.id, lead.creator_id, "relevance"), latest(db, lead.id, lead.creator_id, "outcome")
    history = db.scalars(select(LeadFeedback).where(
        LeadFeedback.lead_id == lead.id, LeadFeedback.creator_id == lead.creator_id,
        LeadFeedback.kind.in_(("relevance", "outcome"))).order_by(LeadFeedback.created_at.desc(), LeadFeedback.id.desc())
        .limit(HISTORY_LIMIT)).all()
    return {
        "relevance": _row_out(cur_rel) if lead.relevance_feedback and cur_rel else (
            {"value": lead.relevance_feedback, "label": RELEVANCE_LABELS[lead.relevance_feedback], "reasons": [],
             "note": None, "source": "creator_reported", "source_label": SOURCE_LABELS["creator_reported"],
             "created_at": lead.feedback_at.isoformat() if lead.feedback_at else None}
            if lead.relevance_feedback else None),
        "outcome": _row_out(cur_out) if lead.outcome and cur_out else None,
        "history": [_row_out(r, True) for r in history],
        "prompt": prompt_for(lead, rel, brand_name, now), "options": options(),
        "privacy_note": "Your notes are private to you. Feedback does not change your CRM stage or the score, and nothing is sent to brands.",
    }
