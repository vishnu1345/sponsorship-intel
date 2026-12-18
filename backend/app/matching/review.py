"""Event review (Phase 9) and the bridge from accepted discovery candidates to events. Manual CLI: access to it
is access to the database (same convention as app.agents.review); there is no admin dashboard.

    python -m app.matching.review events [--status candidate|accepted|rejected] [--limit N]
    python -m app.matching.review event <id>
    python -m app.matching.review accept <id> --signal-type TYPE [--event-date YYYY-MM-DD] [--expires-at YYYY-MM-DD]
              [--collaboration-confirmed] [--unresolved] [--min-audience N] [--notes TEXT]
    python -m app.matching.review reject <id> [--notes TEXT]
    python -m app.matching.review lead <lead-id>        # why a lead got its score (breakdown + explanations)
    python -m app.matching.review runs [--limit N]      # matching job history

Every value a reviewer enters must come from the event's evidence: a known event date, an explicit deadline or
campaign end, an explicit creator collaboration call (only for creator-facing signal types), an explicit audience
requirement. Accepting an event makes it ELIGIBLE for recommendations; it does not confirm sponsorship intent
unless --collaboration-confirmed is given for a confirmable signal type.
"""

from __future__ import annotations

import argparse
import json
import sys
import uuid
from datetime import UTC, date, datetime, time

from sqlalchemy import create_engine, select, text
from sqlalchemy.orm import Session, sessionmaker

from app.agents.signals import CONFIRMABLE_SIGNAL_TYPES, SIGNAL_TYPES
from app.db import normalize_database_url
from app.models import DiscoveryCandidate, DiscoveryEvidence, Event, EventDecision, Lead, MatchingRun


class ReviewError(ValueError):
    pass


def _clean_notes(notes: str | None) -> str | None:
    return (notes or "").strip()[:1000] or None


def accept_event(s: Session, event_id: uuid.UUID, *, signal_type: str, event_date: datetime | None = None,
                 expires_at: datetime | None = None, collaboration_confirmed: bool = False, unresolved: bool = False,
                 min_audience_size: int | None = None, notes: str | None = None, now: datetime | None = None,
                 commit: bool = True, actor: str = "reviewer") -> Event:
    """Manual decisions are sticky (review_source='manual'): the automatic eligibility policy (app.signals) never
    changes them; `reconsider` (admin) hands an event back to automation."""
    event = s.get(Event, event_id, with_for_update=True)
    if event is None:
        raise ReviewError("event not found")
    if signal_type not in SIGNAL_TYPES:
        raise ReviewError(f"unknown signal type; allowed: {', '.join(SIGNAL_TYPES)}")
    if collaboration_confirmed and signal_type not in CONFIRMABLE_SIGNAL_TYPES:
        raise ReviewError("creator collaboration can only be confirmed for: " + ", ".join(sorted(CONFIRMABLE_SIGNAL_TYPES)))
    if min_audience_size is not None and min_audience_size < 0:
        raise ReviewError("min audience size must be >= 0")
    if expires_at is not None and event_date is not None and expires_at < event_date:
        raise ReviewError("expires_at is before the event date")
    previous = event.status
    event.status = "accepted"
    event.signal_type = signal_type
    if event_date is not None:
        event.event_date, event.event_date_source = event_date, "reviewer"
    event.expires_at = expires_at
    event.creator_collaboration_confirmed = collaboration_confirmed
    event.has_unresolved_information = unresolved
    event.min_audience_size = min_audience_size
    event.review_notes = _clean_notes(notes)
    event.reviewed_at = now or datetime.now(UTC)
    _manual(s, event, previous, actor)
    if commit:
        s.commit()
    return event


def reject_event(s: Session, event_id: uuid.UUID, notes: str | None = None, now: datetime | None = None,
                 commit: bool = True, actor: str = "reviewer") -> Event:
    event = s.get(Event, event_id, with_for_update=True)
    if event is None:
        raise ReviewError("event not found")
    previous = event.status
    event.status = "rejected"
    event.creator_collaboration_confirmed = False
    event.review_notes = _clean_notes(notes)
    event.reviewed_at = now or datetime.now(UTC)
    _manual(s, event, previous, actor)
    if commit:
        s.commit()
    return event


def _manual(s: Session, event: Event, previous: str, actor: str) -> None:
    event.review_source, event.needs_evaluation = "manual", False
    s.add(EventDecision(event_id=event.id, previous_status=previous, status=event.status,
                        signal_type=event.signal_type, evidence_confidence=event.evidence_confidence,
                        reasons=["manual_decision"], policy_version=None, actor=actor[:100]))


def promote_candidate(s: Session, candidate: DiscoveryCandidate, now: datetime) -> uuid.UUID | None:
    """Called when a reviewer ACCEPTS a discovery candidate (same transaction, not committed here).

    - Candidate about a registered brand with no event: create an accepted event (origin discovery_candidate) from
      the reviewed title / observed fact, signal type, validated event date and the confirmation flag.
    - Candidate linked to an unreviewed Phase 6 event: the reviewer accepted this finding about it, so the event
      is accepted with the candidate's signal type (its evidence adds to the event's own articles).
    - Proposed / ambiguous brands are not promoted: a lead needs a registered brand (returns None)."""
    if candidate.brand_id is None:
        return None
    if candidate.event_id is not None:
        event = s.get(Event, candidate.event_id, with_for_update=True)
        if event is not None and event.status == "candidate":
            event.status, event.signal_type, event.reviewed_at = "accepted", candidate.signal_type, now
            event.review_notes = f"accepted via discovery candidate {candidate.id}"
            event.review_source, event.needs_evaluation = "discovery_candidate", False
            if candidate.event_date is not None and event.event_date is None:
                event.event_date, event.event_date_source = candidate.event_date, "discovery_evidence"
        if event is not None and event.status == "accepted" and candidate.sponsorship_confirmed \
                and event.signal_type in CONFIRMABLE_SIGNAL_TYPES:
            event.creator_collaboration_confirmed = True
        return candidate.event_id
    evidence = s.scalars(select(DiscoveryEvidence).where(DiscoveryEvidence.candidate_id == candidate.id)).all()
    published = sorted(e.published_at for e in evidence if e.published_at is not None)
    first = published[0] if published else candidate.created_at
    last = max(published[-1] if published else first, first)
    article = next((e.article_id for e in sorted(evidence, key=lambda e: str(e.id)) if e.article_id), None)
    event = Event(brand_id=candidate.brand_id, name=candidate.title, description=candidate.observed_fact,
                  status="accepted", origin="discovery_candidate", signal_type=candidate.signal_type,
                  representative_article_id=article, first_seen_at=first, last_seen_at=last,
                  event_date=candidate.event_date, event_date_source="discovery_evidence" if candidate.event_date else None,
                  creator_collaboration_confirmed=candidate.sponsorship_confirmed and
                  candidate.signal_type in CONFIRMABLE_SIGNAL_TYPES,
                  reviewed_at=now, review_notes=f"created from accepted discovery candidate {candidate.id}",
                  review_source="discovery_candidate", needs_evaluation=False)
    s.add(event)
    s.flush()
    candidate.event_id = event.id
    return event.id


def _day(value: str) -> datetime:
    return datetime.combine(date.fromisoformat(value), time(0), tzinfo=UTC)


def _event_view(s: Session, e: Event) -> dict:
    n = s.execute(text("SELECT count(*) FROM event_articles WHERE event_id = :e"), {"e": e.id}).scalar_one()
    brand = s.execute(text("SELECT name FROM brands WHERE id = :b"), {"b": e.brand_id}).scalar_one()
    return {"id": str(e.id), "brand": brand, "name": e.name, "status": e.status, "origin": e.origin,
            "signal_type": e.signal_type, "first_seen_at": e.first_seen_at, "event_date": e.event_date,
            "event_date_source": e.event_date_source, "expires_at": e.expires_at,
            "creator_collaboration_confirmed": e.creator_collaboration_confirmed,
            "has_unresolved_information": e.has_unresolved_information, "min_audience_size": e.min_audience_size,
            "supporting_articles": n, "reviewed_at": e.reviewed_at, "review_notes": e.review_notes}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.matching.review", description="Review events; inspect leads.")
    sub = parser.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("events")
    p.add_argument("--status", choices=["candidate", "accepted", "rejected"])
    p.add_argument("--limit", type=int, default=20)
    sub.add_parser("event").add_argument("id", type=uuid.UUID)
    a = sub.add_parser("accept")
    a.add_argument("id", type=uuid.UUID)
    a.add_argument("--signal-type", required=True)
    a.add_argument("--event-date", type=_day)
    a.add_argument("--expires-at", type=_day)
    a.add_argument("--collaboration-confirmed", action="store_true")
    a.add_argument("--unresolved", action="store_true")
    a.add_argument("--min-audience", type=int)
    a.add_argument("--notes")
    r = sub.add_parser("reject")
    r.add_argument("id", type=uuid.UUID)
    r.add_argument("--notes")
    sub.add_parser("lead").add_argument("id", type=uuid.UUID)
    sub.add_parser("runs").add_argument("--limit", type=int, default=10)
    args = parser.parse_args(argv)

    from app.matching.settings import MatchingSettings

    engine = create_engine(normalize_database_url(MatchingSettings().database_url), hide_parameters=True)  # type: ignore[call-arg]
    try:
        with sessionmaker(bind=engine, expire_on_commit=False)() as s:
            if args.cmd == "events":
                q = select(Event).order_by(Event.first_seen_at.desc()).limit(max(1, min(args.limit, 200)))
                if args.status:
                    q = q.where(Event.status == args.status)
                out = [_event_view(s, e) for e in s.scalars(q)]
            elif args.cmd == "event":
                e = s.get(Event, args.id)
                out = _event_view(s, e) if e else None
            elif args.cmd in ("accept", "reject"):
                try:
                    if args.cmd == "accept":
                        e = accept_event(s, args.id, signal_type=args.signal_type, event_date=args.event_date,
                                         expires_at=args.expires_at, collaboration_confirmed=args.collaboration_confirmed,
                                         unresolved=args.unresolved, min_audience_size=args.min_audience, notes=args.notes)
                    else:
                        e = reject_event(s, args.id, args.notes)
                except ReviewError as exc:
                    print(f"error: {exc}", file=sys.stderr)
                    return 1
                out = _event_view(s, e)
            elif args.cmd == "lead":
                lead = s.get(Lead, args.id)
                out = None if lead is None else {
                    "id": str(lead.id), "creator_id": str(lead.creator_id), "event_id": str(lead.event_id),
                    "status": lead.status, "score": float(lead.score), "tier": lead.tier,
                    "scoring_version": lead.scoring_version, "last_scored_at": lead.last_scored_at,
                    "last_notified_at": lead.last_notified_at, "breakdown": lead.score_breakdown}
            else:
                out = [{c: getattr(run, c) for c in (
                    "id", "trigger", "status", "scoring_version", "started_at", "duration_ms", "eligible_events",
                    "creators_selected", "creators_processed", "candidates_retrieved", "leads_created", "leads_updated",
                    "excluded_ineligible", "leads_expired", "leads_withdrawn", "embeddings_generated", "failures",
                    "error_summary")} for run in s.scalars(select(MatchingRun).order_by(MatchingRun.started_at.desc())
                                                          .limit(max(1, min(args.limit, 100))))]
            if out is None:
                print("not found", file=sys.stderr)
                return 1
            print(json.dumps(out, indent=2, ensure_ascii=False, default=str))
    finally:
        engine.dispose()
    return 0


if __name__ == "__main__":
    sys.exit(main())
