"""Candidate inspection and human review (manual CLI; admin-only by virtue of DB access).

    python -m app.agents.review candidates [--status pending_review]
    python -m app.agents.review candidate <id>
    python -m app.agents.review runs
    python -m app.agents.review run <id>                  # full execution trace
    python -m app.agents.review decide <id> accept|reject|duplicate [--notes TEXT] [--sponsorship-confirmed]

Review changes the candidate row and, when a candidate about a REGISTERED brand is accepted, creates
(or accepts) the corresponding event (Phase 9, app.matching.review.promote_candidate), which makes it eligible
for creator recommendations. It never creates brands and never contacts anyone. --sponsorship-confirmed is allowed only when
accepting a candidate whose signal type can state sponsorship intent (influencer campaign,
public creator recruitment), and only a human can set it."""

from __future__ import annotations

import argparse
import json
import sys
import uuid
from datetime import UTC, datetime

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.agents import inspect
from app.agents.config import AgentSettings
from app.agents.signals import CONFIRMABLE_SIGNAL_TYPES
from app.db import normalize_database_url
from app.models import DiscoveryCandidate

DECISIONS = {"accept": "accepted", "reject": "rejected", "duplicate": "duplicate"}


def decide(session, candidate_id: uuid.UUID, decision: str, notes: str | None, confirmed: bool,
           now: datetime | None = None) -> DiscoveryCandidate:
    candidate = session.get(DiscoveryCandidate, candidate_id, with_for_update=True)
    if candidate is None:
        raise ValueError("candidate not found")
    status = DECISIONS[decision]
    if confirmed and (status != "accepted" or candidate.signal_type not in CONFIRMABLE_SIGNAL_TYPES):
        raise ValueError("sponsorship can only be confirmed when accepting a candidate of type "
                         + ", ".join(sorted(CONFIRMABLE_SIGNAL_TYPES)))
    candidate.status = status
    candidate.sponsorship_confirmed = confirmed
    candidate.review_notes = (notes or "").strip()[:1000] or None
    candidate.reviewed_at = now or datetime.now(UTC)
    if status == "accepted":  # Phase 9: an accepted finding about a registered brand becomes an accepted event
        from app.matching.review import promote_candidate

        promote_candidate(session, candidate, candidate.reviewed_at)
    session.commit()
    return candidate


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Inspect and review discovery candidates.")
    sub = parser.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("candidates")
    p.add_argument("--status", choices=["pending_review", "accepted", "rejected", "duplicate", "routed",
                                                   "corroborated", "not_corroborated"])
    p.add_argument("--limit", type=int, default=20)
    sub.add_parser("candidate").add_argument("id", type=uuid.UUID)
    sub.add_parser("runs").add_argument("--limit", type=int, default=20)
    sub.add_parser("run").add_argument("id", type=uuid.UUID)
    d = sub.add_parser("decide")
    d.add_argument("id", type=uuid.UUID)
    d.add_argument("decision", choices=sorted(DECISIONS))
    d.add_argument("--notes")
    d.add_argument("--sponsorship-confirmed", action="store_true")
    args = parser.parse_args(argv)

    settings = AgentSettings()  # type: ignore[call-arg]
    engine = create_engine(normalize_database_url(settings.database_url), hide_parameters=True)
    try:
        with sessionmaker(bind=engine, expire_on_commit=False)() as s:
            if args.cmd == "candidates":
                out = inspect.list_candidates(s, args.status, max(1, min(args.limit, 100)), 0)[0]
            elif args.cmd == "candidate":
                out = inspect.get_candidate(s, args.id)
            elif args.cmd == "runs":
                out = inspect.list_runs(s, max(1, min(args.limit, 100)), 0)[0]
            elif args.cmd == "run":
                out = inspect.get_run(s, args.id)
            else:
                try:
                    decide(s, args.id, args.decision, args.notes, args.sponsorship_confirmed)
                except ValueError as exc:
                    print(f"error: {exc}", file=sys.stderr)
                    return 1
                out = inspect.get_candidate(s, args.id)
            if out is None:
                print("not found", file=sys.stderr)
                return 1
            print(json.dumps(out, indent=2, ensure_ascii=False, default=str))
    finally:
        engine.dispose()
    return 0


if __name__ == "__main__":
    sys.exit(main())
