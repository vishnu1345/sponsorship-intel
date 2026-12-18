"""Operational commands for the signal pipeline (Phase 15B). Routine processing needs NONE of these: the
article-processor runs classification, event generation and eligibility after every cycle.

    python -m app.signals status                               # signal / event / lead counts, last cycle
    python -m app.signals signals [--type T] [--role R] [--limit N]   # classified (article, brand) pairs
    python -m app.signals events [--status S] [--source manual|auto_policy|...] [--q TEXT] [--limit N]
    python -m app.signals event ID                             # evidence quotes, roles, decision log
    python -m app.signals run [--reclassify]                   # one cycle now (same code as the worker; locked)
"""

from __future__ import annotations

import argparse
import json
import sys
import uuid

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.db import normalize_database_url
from app.signals import views


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.signals", description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("status")
    p = sub.add_parser("signals")
    p.add_argument("--type")
    p.add_argument("--role")
    p.add_argument("--limit", type=int, default=30)
    e = sub.add_parser("events")
    e.add_argument("--status", choices=["candidate", "accepted", "rejected"])
    e.add_argument("--source", choices=["manual", "auto_policy", "discovery_candidate", "unreviewed"])
    e.add_argument("--q")
    e.add_argument("--limit", type=int, default=30)
    sub.add_parser("event").add_argument("id", type=uuid.UUID)
    sub.add_parser("run").add_argument("--reclassify", action="store_true")
    args = parser.parse_args(argv)

    from app.signals.config import get_signal_settings

    settings = get_signal_settings()
    engine = create_engine(normalize_database_url(settings.database_url), pool_pre_ping=True, hide_parameters=True)
    sessions = sessionmaker(bind=engine, expire_on_commit=False, autoflush=False)
    try:
        limit = max(1, min(getattr(args, "limit", 30), 500))
        with sessions() as s:
            if args.cmd == "status":
                out = views.summary(s) | {"policy": settings.policy.as_dict(),
                                          "classification_version": settings.classification_version}
            elif args.cmd == "signals":
                out = views.list_signals(s, signal_type=args.type, role=args.role, limit=limit, offset=0)
            elif args.cmd == "events":
                out = views.list_events(s, status=args.status, signal_type=None, review_source=args.source, q=args.q,
                                        limit=limit, offset=0)[0]
            elif args.cmd == "event":
                out = views.event_detail(s, args.id)
            else:
                out = None
        if args.cmd == "run":
            from app.processing.config import get_processing_settings
            from app.signals.service import SignalService

            window = get_processing_settings().event_window_hours
            out = SignalService(sessions, settings, event_window_hours=window).run_cycle(
                reclassify=args.reclassify).as_dict()
        if out is None:
            print("not found", file=sys.stderr)
            return 1
        print(json.dumps(out, indent=2, ensure_ascii=False, default=str))
    finally:
        engine.dispose()
    return 0


if __name__ == "__main__":
    sys.exit(main())
