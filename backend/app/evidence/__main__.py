"""Operator commands for the unified evidence layer (MS1). Routine mirroring needs NONE of these: the article-processor
runs the mirror after every cycle.

    python -m app.evidence status [--include-synthetic]    # evidence / signal counts, mirror cursor
    python -m app.evidence mirror [--batches N]            # one mirror cycle now (idempotent, bounded)
    python -m app.evidence reset-cursor                    # re-scan every classified article signal (idempotent)
    python -m app.evidence open-identities [--limit N]     # ambiguous / unresolved brand identities to investigate
    python -m app.evidence adapters                        # registered adapters, enabled flag, last status
    python -m app.evidence enable|disable ADAPTER [--reason TEXT]
"""

from __future__ import annotations

import argparse
import json
import sys

from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from app.db import normalize_database_url


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.evidence", description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    st = sub.add_parser("status")
    st.add_argument("--include-synthetic", action="store_true")
    mi = sub.add_parser("mirror")
    mi.add_argument("--batches", type=int, default=1)
    sub.add_parser("reset-cursor")
    oi = sub.add_parser("open-identities")
    oi.add_argument("--limit", type=int, default=50)
    sub.add_parser("adapters")
    for name in ("enable", "disable"):
        p = sub.add_parser(name)
        p.add_argument("adapter")
        p.add_argument("--reason")
    args = parser.parse_args(argv)

    from app.evidence import adapters  # noqa: F401  (registers adapters)
    from app.evidence import views
    from app.evidence.adapters.runner import adapter_overview, set_enabled
    from app.evidence.config import get_evidence_settings
    from app.evidence.legacy import STATE_KEY, EvidenceMirror

    settings = get_evidence_settings()
    if not settings.database_url:
        print("DATABASE_URL is not set", file=sys.stderr)
        return 1
    engine = create_engine(normalize_database_url(settings.database_url), pool_pre_ping=True, hide_parameters=True)
    sessions = sessionmaker(bind=engine, expire_on_commit=False, autoflush=False)
    try:
        if args.cmd == "status":
            with sessions() as s:
                print(json.dumps(views.summary(s, include_synthetic=args.include_synthetic), indent=2, default=str))
        elif args.cmd == "mirror":
            report = EvidenceMirror(sessions, settings).run_cycle(max_batches=max(1, min(args.batches, 100)))
            print(json.dumps(report.as_dict(), indent=2))
        elif args.cmd == "reset-cursor":
            with sessions() as s, s.begin():
                s.execute(text("DELETE FROM pipeline_state WHERE key = :k"), {"k": STATE_KEY})
            print("mirror cursor reset: the next mirror cycle re-scans classified signals (idempotent)")
        elif args.cmd == "open-identities":
            with sessions() as s:
                for row in views.open_identities(s, max(1, min(args.limit, 500))):
                    print(" | ".join("" if v is None else str(v) for v in row))
        elif args.cmd == "adapters":
            with sessions() as s:
                for row in adapter_overview(s):
                    print(json.dumps(row))
            print(f"master switch EVIDENCE_ADAPTERS_ENABLED={settings.evidence_adapters_enabled}; "
                  f"config-disabled: {sorted(settings.disabled_adapters)}")
        else:
            with sessions() as s, s.begin():
                set_enabled(s, args.adapter, args.cmd == "enable", args.reason)
            print(f"{args.adapter}: {'enabled' if args.cmd == 'enable' else 'disabled'}")
    finally:
        engine.dispose()
    return 0


if __name__ == "__main__":
    sys.exit(main())
