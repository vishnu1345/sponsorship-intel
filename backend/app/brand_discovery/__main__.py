"""Operational commands for automatic brand discovery (Phase 15A). Routine processing needs NONE of these: the
article-processor runs the lifecycle after every cycle.

    python -m app.brand_discovery status                    # counts by state, last cycle, unresolved mentions
    python -m app.brand_discovery candidates [--status S] [--limit N] [--q TEXT]
    python -m app.brand_discovery show NAME                 # one candidate: reasons, evidence quotes, decisions
    python -m app.brand_discovery run [--reconsider]        # one cycle now (same code as the worker; lock-protected)
    python -m app.brand_discovery preview [--limit N]       # read-only: what the CURRENT policy would decide
"""

from __future__ import annotations

import argparse
import json
import sys

from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from app.brand_discovery import views
from app.db import normalize_database_url


def _sessions(settings):
    engine = create_engine(normalize_database_url(settings.database_url), pool_pre_ping=True, hide_parameters=True)
    return sessionmaker(bind=engine, expire_on_commit=False, autoflush=False)


def status(sessions) -> dict:
    with sessions() as s:
        return views.summary(s)


def candidates(sessions, status_filter: str | None, limit: int, q: str | None) -> list[dict]:
    with sessions() as s:
        return views.list_candidates(s, status=status_filter, q=q, limit=limit, offset=0)[0]


def show(sessions, name: str) -> dict | None:
    from app.normalization import normalize_name

    with sessions() as s:
        cid = s.execute(text("SELECT id FROM brand_candidates WHERE normalized_name = :n"),
                        {"n": normalize_name(name)}).scalar()
        return views.candidate_detail(s, cid) if cid else None


def preview(sessions, settings, limit: int) -> dict:
    from app.brand_discovery.rules import MentionEvidence, assess
    from app.brand_discovery.service import BrandDiscoveryService

    svc = BrandDiscoveryService(sessions, settings)
    out: dict[str, list] = {}
    with sessions() as s:
        pubs = svc._publishers(s)
        cands = s.execute(text("SELECT id, display_name, normalized_name FROM brand_candidates "
                               "ORDER BY article_count DESC, display_name")).all()
        for c in cands:
            ms = [MentionEvidence(str(r.eid), str(r.article_id), str(r.source_id), r.name, r.source_field,
                                  r.start_offset, r.end_offset, r.ft or "") for r in s.execute(text("""
                SELECT e.id eid, e.article_id, a.source_id, e.name, e.source_field, e.start_offset, e.end_offset,
                       CASE e.source_field WHEN 'title' THEN a.title ELSE a.summary END ft
                FROM brand_candidate_mentions m JOIN article_entities e ON e.id = m.entity_id
                JOIN articles a ON a.id = m.article_id WHERE m.candidate_id = :c"""), {"c": c.id})]
            a = assess(c.display_name, c.normalized_name, ms, publishers=pubs,
                       longer_org_names=svc._longer_org_names(s, c.normalized_name), policy=settings.policy)
            out.setdefault(a.outcome, []).append(f"{c.display_name} [{a.score}] {','.join(a.reasons)}")
    return {k: (v[:limit] + ([f"... {len(v) - limit} more"] if len(v) > limit else [])) for k, v in out.items()}


def main(argv: list[str] | None = None) -> int:
    from app.brand_discovery.config import get_brand_discovery_settings

    p = argparse.ArgumentParser(prog="python -m app.brand_discovery", description=__doc__.splitlines()[0])
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("status")
    c = sub.add_parser("candidates")
    c.add_argument("--status", default=None)
    c.add_argument("--limit", type=int, default=50)
    c.add_argument("--q", default=None)
    sh = sub.add_parser("show")
    sh.add_argument("name")
    r = sub.add_parser("run")
    r.add_argument("--reconsider", action="store_true", help="re-evaluate every unresolved candidate")
    pv = sub.add_parser("preview")
    pv.add_argument("--limit", type=int, default=60)
    args = p.parse_args(argv)
    settings = get_brand_discovery_settings()
    sessions = _sessions(settings)
    if args.cmd == "status":
        out = status(sessions)
    elif args.cmd == "candidates":
        out = candidates(sessions, args.status, max(1, min(args.limit, 1000)), args.q)
    elif args.cmd == "show":
        out = show(sessions, args.name)
        if out is None:
            print("not found", file=sys.stderr)
            return 1
    elif args.cmd == "preview":
        out = preview(sessions, settings, args.limit)
    else:
        from app.brand_discovery.service import BrandDiscoveryService
        from app.processing.config import get_processing_settings

        window = get_processing_settings().event_window_hours
        out = BrandDiscoveryService(sessions, settings, event_window_hours=window).run_cycle(
            reconsider=args.reconsider).as_dict()
    print(json.dumps(out, indent=2, default=str, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
