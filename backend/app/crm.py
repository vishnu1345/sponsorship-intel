"""Creator CRM (Phase 10): one tenant-owned relationship per (creator, brand), shared by all of the creator's leads
for that brand, a manual stage pipeline, an append-only stage history and private notes.

Separate concepts (never derived from one another):
  recommendation state  leads.status (active/saved/dismissed/expired/withdrawn: matching + creator feedback)
  eligibility           leads.score_breakdown.final.eligible (matching)
  CRM stage             creator_brand_relationships.crm_stage (creator only; the matching worker never touches it)
  creator feedback      leads.relevance_feedback + lead_feedback history
  notification          app.matching.notifications (cooldown on leads.last_notified_at)

Stages (all set manually by the creator in this phase; the platform sends nothing and infers nothing):
  new             no action recorded yet (also shown for leads without a relationship row)
  researching     the creator is looking into the brand
  contacted       the creator reports having reached out (creator_reported timestamps; not a delivery receipt)
  awaiting_reply  the creator is waiting for an answer (requires a recorded contact)
  interested      the creator reports the brand expressed interest (only ever set explicitly by the creator)
  not_interested  the creator reports the brand declined (or the creator decided against it)
  closed          the creator closed this relationship for now (can be reopened)
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.models import CRM_STAGES, CreatorBrandNote, CreatorBrandRelationship, CrmStatusHistory

STAGE_LABELS = {
    "new": "New", "researching": "Researching", "contacted": "Contacted", "awaiting_reply": "Awaiting reply",
    "interested": "Interested", "not_interested": "Not interested", "closed": "Closed",
}
STAGE_DESCRIPTIONS = {
    "new": "No action recorded yet.",
    "researching": "You are researching this brand.",
    "contacted": "You reported reaching out to this brand (recorded by you; the platform sent nothing).",
    "awaiting_reply": "You are waiting for the brand to reply.",
    "interested": "You reported that the brand expressed interest.",
    "not_interested": "You reported that the brand declined, or you decided not to pursue it.",
    "closed": "You closed this relationship for now. It can be reopened.",
}
# Permissive on purpose: creators must be able to record what really happened, correct mistakes and reopen.
ALLOWED_TRANSITIONS: dict[str, frozenset[str]] = {
    "new": frozenset({"researching", "contacted", "interested", "not_interested", "closed"}),
    "researching": frozenset({"new", "contacted", "interested", "not_interested", "closed"}),
    "contacted": frozenset({"researching", "awaiting_reply", "interested", "not_interested", "closed"}),
    "awaiting_reply": frozenset({"contacted", "interested", "not_interested", "closed"}),
    "interested": frozenset({"contacted", "awaiting_reply", "not_interested", "closed"}),
    "not_interested": frozenset({"researching", "contacted", "interested", "closed"}),
    "closed": frozenset({"researching", "contacted", "interested"}),
}
REQUIRES_RECORDED_CONTACT = frozenset({"awaiting_reply"})
CONTACT_BACKDATE_LIMIT = timedelta(days=365)
NOTE_MAX = 5000
REASON_MAX = 500

assert set(ALLOWED_TRANSITIONS) == set(CRM_STAGES) == set(STAGE_LABELS)


class TransitionError(ValueError):
    pass


def get_relationship(s: Session, creator_id: uuid.UUID, brand_id: uuid.UUID, *,
                     lock: bool = False) -> CreatorBrandRelationship | None:
    q = select(CreatorBrandRelationship).where(CreatorBrandRelationship.creator_id == creator_id,
                                               CreatorBrandRelationship.brand_id == brand_id)
    return s.scalar(q.with_for_update() if lock else q)


def ensure_relationship(s: Session, creator_id: uuid.UUID, brand_id: uuid.UUID, *,
                        lock: bool = True) -> CreatorBrandRelationship:
    """Idempotent: INSERT … ON CONFLICT DO NOTHING, then read (concurrent callers end with the same row)."""
    s.execute(insert(CreatorBrandRelationship).values(id=uuid.uuid4(), creator_id=creator_id, brand_id=brand_id,
                                                      crm_stage="new")
              .on_conflict_do_nothing(constraint="uq_creator_brand_relationships_pair"))
    rel = get_relationship(s, creator_id, brand_id, lock=lock)
    assert rel is not None
    return rel


def change_stage(s: Session, creator_id: uuid.UUID, brand_id: uuid.UUID, new_stage: str, *,
                 lead_id: uuid.UUID | None = None, reason: str | None = None,
                 contacted_at: datetime | None = None, now: datetime | None = None
                 ) -> tuple[CreatorBrandRelationship, CrmStatusHistory | None]:
    """Validate and apply a manual stage change with its history row, in the caller's transaction (not committed).
    Same stage -> no change and no history row. Raises TransitionError."""
    fixed_now = now
    now = now or datetime.now(UTC)
    if new_stage not in STAGE_LABELS:
        raise TransitionError(f"unknown stage; allowed: {', '.join(CRM_STAGES)}")
    reason = " ".join((reason or "").split()) or None
    if reason and len(reason) > REASON_MAX:
        raise TransitionError(f"reason must be at most {REASON_MAX} characters")
    if contacted_at is not None:
        if new_stage != "contacted":
            raise TransitionError("contacted_at can only be given when marking the brand as contacted")
        if contacted_at > now + timedelta(minutes=5) or contacted_at < now - CONTACT_BACKDATE_LIMIT:
            raise TransitionError("contacted_at must be within the last 365 days and not in the future")
    rel = ensure_relationship(s, creator_id, brand_id, lock=True)
    now = fixed_now or datetime.now(UTC)  # after the row lock: history timestamps follow the commit order
    old = rel.crm_stage
    if new_stage == old:
        return rel, None
    if new_stage not in ALLOWED_TRANSITIONS[old]:
        raise TransitionError(f"cannot move from {STAGE_LABELS[old]} to {STAGE_LABELS[new_stage]}; allowed: "
                              + ", ".join(STAGE_LABELS[x] for x in CRM_STAGES if x in ALLOWED_TRANSITIONS[old]))
    if new_stage in REQUIRES_RECORDED_CONTACT and rel.first_contacted_at is None:
        raise TransitionError("mark the brand as contacted before waiting for a reply")
    if new_stage == "contacted":  # creator-reported; the platform delivered nothing
        when = contacted_at or now
        rel.first_contacted_at = min(rel.first_contacted_at, when) if rel.first_contacted_at else when
        rel.last_contacted_at = max(rel.last_contacted_at, when) if rel.last_contacted_at else when
        rel.contact_source = "creator_reported"
    rel.crm_stage = new_stage
    rel.updated_at = now
    entry = CrmStatusHistory(relationship_id=rel.id, creator_id=creator_id, lead_id=lead_id, previous_stage=old,
                             new_stage=new_stage, actor="creator", change_source="manual", reason=reason,
                             created_at=now)
    s.add(entry)
    s.flush()
    return rel, entry


def history(s: Session, relationship_id: uuid.UUID, creator_id: uuid.UUID, limit: int = 50) -> list[CrmStatusHistory]:
    return list(s.scalars(select(CrmStatusHistory).where(CrmStatusHistory.relationship_id == relationship_id,
                                                         CrmStatusHistory.creator_id == creator_id)
                          .order_by(CrmStatusHistory.created_at.desc(), CrmStatusHistory.id).limit(limit)))


def clean_note(content: str) -> str:
    content = (content or "").replace("\r\n", "\n").strip()
    if not content:
        raise ValueError("note must not be empty")
    if len(content) > NOTE_MAX:
        raise ValueError(f"note must be at most {NOTE_MAX} characters")
    if any(ord(ch) < 32 and ch not in "\n\t" for ch in content):
        raise ValueError("note must not contain control characters")
    return content


def notes(s: Session, relationship_id: uuid.UUID, creator_id: uuid.UUID) -> list[CreatorBrandNote]:
    return list(s.scalars(select(CreatorBrandNote).where(CreatorBrandNote.relationship_id == relationship_id,
                                                         CreatorBrandNote.creator_id == creator_id)
                          .order_by(CreatorBrandNote.created_at.desc(), CreatorBrandNote.id)))


def relationship_stages(s: Session, creator_id: uuid.UUID, brand_ids: list[uuid.UUID]) -> dict[uuid.UUID, CreatorBrandRelationship]:
    if not brand_ids:
        return {}
    rows = s.scalars(select(CreatorBrandRelationship).where(CreatorBrandRelationship.creator_id == creator_id,
                                                            CreatorBrandRelationship.brand_id.in_(brand_ids)))
    return {r.brand_id: r for r in rows}


def leads_for_brand(s: Session, creator_id: uuid.UUID, brand_id: uuid.UUID) -> list[tuple]:
    return list(s.execute(text("""
        SELECT l.id, e.name, l.status FROM leads l JOIN events e ON e.id = l.event_id
        WHERE l.creator_id = :c AND l.brand_id = :b ORDER BY l.score DESC, l.id"""), {"c": creator_id, "b": brand_id}))
