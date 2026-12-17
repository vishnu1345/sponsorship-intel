"""Embedding versions, backfill and coverage (manual commands).

    python -m app.embeddings versions
    python -m app.embeddings coverage [--version KEY]
    python -m app.embeddings register --key KEY --model HF_ID --revision COMMIT [--notes TEXT]   (loads the model)
    python -m app.embeddings backfill --version KEY [--kind articles|brands|niches|all] [--batch-size N] [--limit N]
    python -m app.embeddings rebuild --version KEY [--kind ...]      (re-embed everything of that version)
    python -m app.embeddings calibrate --version KEY [--window-hours 72]
    python -m app.embeddings activate KEY --duplicate-threshold X --event-threshold Y
    python -m app.embeddings purge KEY --yes                        (delete vectors of a retired version)

Commands that load a model (register, backfill, rebuild) need the `processor` image:
    docker compose exec article-processor python -m app.embeddings backfill --version multilingual-minilm-l12-v2
Exit codes: 0 ok, 1 error or failed rows, 2 refused (e.g. activation preconditions not met).
"""

from __future__ import annotations

import argparse
import logging
import os
import sys
import time

from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from app.crawler.logfmt import kv
from app.db import normalize_database_url
from app.embeddings import jobs
from app.embeddings.versions import VersionError, get_active, get_by_key, list_versions, register

logger = logging.getLogger("app.embeddings")


def _sessions():
    engine = create_engine(normalize_database_url(os.environ["DATABASE_URL"]), pool_pre_ping=True,
                           hide_parameters=True)
    return engine, sessionmaker(bind=engine, expire_on_commit=False)


def load_provider(model_name: str, revision: str):
    from app.processing.embeddings import SentenceTransformerProvider

    device = os.environ.get("EMBEDDING_DEVICE", "cpu")
    batch = int(os.environ.get("EMBEDDING_BATCH_SIZE", "32"))
    started = time.monotonic()
    provider = SentenceTransformerProvider(model_name, revision, device=device, batch_size=batch)
    logger.info(kv("embeddings.model_loaded", model=model_name, revision=revision[:12], dimensions=provider.dimensions,
                   max_input_tokens=provider.max_input_tokens, load_s=round(time.monotonic() - started, 1)))
    return provider


def cmd_versions(sessions, _args) -> int:
    with sessions() as s:
        for v in list_versions(s):
            print(f"{v.id:>3}  {v.key:<28} {v.status:<9} {v.model_name}@{v.model_revision[:12]}  dims={v.dimensions}  "
                  f"duplicate>={v.duplicate_similarity_threshold}  event>={v.event_similarity_threshold}")
    return 0


def cmd_coverage(sessions, args) -> int:
    with sessions() as s:
        versions = [get_by_key(s, args.version)] if args.version else list_versions(s)
        if None in versions:
            print(f"unknown version {args.version}", file=sys.stderr)
            return 1
        print(f"{'version':<28} {'status':<9} {'kind':<9} {'total':>6} {'current':>8} {'missing':>8} {'stale':>6} {'%':>6}")
        for v in versions:
            for c in jobs.coverage(s, v):
                print(f"{c.version:<28} {c.status:<9} {c.kind:<9} {c.total:>6} {c.embedded:>8} {c.missing:>8} "
                      f"{c.stale:>6} {c.percent:>6}")
    return 0


def cmd_register(sessions, args) -> int:
    provider = load_provider(args.model, args.revision)
    with sessions() as s, s.begin():
        v = register(s, key=args.key, model_name=args.model, model_revision=args.revision,
                     dimensions=provider.dimensions, notes=args.notes)
    print(f"registered {v.short} as candidate (dims={v.dimensions}, max input tokens={provider.max_input_tokens})")
    return 0


def cmd_backfill(sessions, args, *, rebuild: bool = False) -> int:
    with sessions() as s:
        version = get_by_key(s, args.version)
    if version is None:
        print(f"unknown version {args.version}", file=sys.stderr)
        return 1
    if version.status == "retired" and not args.allow_retired:
        print("version is retired; pass --allow-retired to backfill it (e.g. before a rollback)", file=sys.stderr)
        return 2
    provider = load_provider(version.model_name, version.model_revision)
    kinds = jobs.KINDS if args.kind == "all" else (args.kind,)
    failed = 0
    for kind in kinds:
        if kind == "articles":
            report = jobs.backfill_articles(sessions, provider, version, batch_size=args.batch_size, limit=args.limit,
                                            rebuild=rebuild)
        else:
            report = jobs.backfill_entities(sessions, provider, version, kind, batch_size=args.batch_size,
                                            rebuild=rebuild)
        print(report.line())
        failed += report.failed
    with sessions() as s:
        for c in jobs.coverage(s, version):
            print(f"coverage {c.kind}: {c.embedded}/{c.total} current ({c.percent}%), missing={c.missing}, stale={c.stale}")
    return 1 if failed else 0


def cmd_calibrate(sessions, args) -> int:
    """Similarity distributions that inform (never set) the thresholds of a version."""
    with sessions() as s:
        version = get_by_key(s, args.version)
        if version is None:
            print(f"unknown version {args.version}", file=sys.stderr)
            return 1
        active = get_active(s)
        compare = [version] + ([active] if active and active.id != version.id else [])
        for v in compare:
            row = s.execute(text("""
                WITH nn AS (
                    SELECT a.id, (SELECT max(1 - (e2.embedding <=> e.embedding))
                                  FROM article_embeddings e2 JOIN articles b ON b.id = e2.article_id
                                  WHERE e2.embedding_version_id = :v AND b.id <> a.id
                                    AND abs(extract(epoch FROM COALESCE(b.published_at, b.fetched_at)
                                                    - COALESCE(a.published_at, a.fetched_at))) <= :w * 3600) AS best
                    FROM articles a JOIN article_embeddings e ON e.article_id = a.id AND e.embedding_version_id = :v
                )
                SELECT count(best), percentile_cont(ARRAY[0.5, 0.9, 0.99]) WITHIN GROUP (ORDER BY best), max(best),
                       count(*) FILTER (WHERE best >= 0.75), count(*) FILTER (WHERE best >= 0.85),
                       count(*) FILTER (WHERE best >= 0.90), count(*) FILTER (WHERE best >= 0.95)
                FROM nn
            """), {"v": v.id, "w": args.window_hours}).one()
            n, pct, mx, c75, c85, c90, c95 = row
            pct = [round(p, 3) for p in (pct or [])] if n else []
            print(f"{v.key} ({v.status}): nearest neighbour within {args.window_hours:g} h for {n} articles: "
                  f"p50/p90/p99={pct} max={round(mx, 3) if mx is not None else None}; "
                  f"articles with a neighbour >=0.75: {c75}, >=0.85: {c85}, >=0.90: {c90}, >=0.95: {c95}")
        if active and active.id != version.id:
            pairs = s.execute(text("""
                SELECT 'duplicate:' || l.match_type, round(l.similarity_score::numeric, 3),
                       round((1 - (x.embedding <=> y.embedding))::numeric, 3)
                FROM article_duplicate_links l
                JOIN article_embeddings x ON x.article_id = l.article_id AND x.embedding_version_id = :v
                JOIN article_embeddings y ON y.article_id = l.related_article_id AND y.embedding_version_id = :v
                UNION ALL
                SELECT 'event_member', round(m.similarity_to_representative::numeric, 3),
                       round((1 - (x.embedding <=> y.embedding))::numeric, 3)
                FROM event_articles m JOIN events ev ON ev.id = m.event_id
                JOIN article_embeddings x ON x.article_id = m.article_id AND x.embedding_version_id = :v
                JOIN article_embeddings y ON y.article_id = ev.representative_article_id AND y.embedding_version_id = :v
                WHERE NOT m.is_representative
            """), {"v": version.id}).all()
            print(f"existing duplicate links / event members re-scored with {version.key}: {len(pairs)}")
            for kind, old, new in pairs[:50]:
                print(f"  {kind:<32} {active.key}={old}  {version.key}={new}")
        print("Thresholds are chosen by a person from these numbers and labelled pairs (see CLAUDE.md > Phase 8);"
              " this command never sets them.")
    return 0


def cmd_activate(sessions, args) -> int:
    try:
        result = jobs.activate(sessions, args.key, duplicate_threshold=args.duplicate_threshold,
                               event_threshold=args.event_threshold)
    except VersionError as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return 2
    print(f"active: {result.activated}; retired: {result.retired}. Restart nothing: the article-processor "
          "switches models at its next cycle.")
    return 0


def cmd_purge(sessions, args) -> int:
    if not args.yes:
        print("purge deletes every stored vector of the version and cannot be undone; pass --yes", file=sys.stderr)
        return 2
    try:
        print(jobs.purge(sessions, args.key))
    except VersionError as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return 2
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.embeddings", description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("versions")
    p = sub.add_parser("coverage")
    p.add_argument("--version")
    p = sub.add_parser("register")
    p.add_argument("--key", required=True)
    p.add_argument("--model", required=True)
    p.add_argument("--revision", required=True)
    p.add_argument("--notes")
    for name in ("backfill", "rebuild"):
        p = sub.add_parser(name)
        p.add_argument("--version", required=True)
        p.add_argument("--kind", choices=(*jobs.KINDS, "all"), default="all")
        p.add_argument("--batch-size", type=int, default=64)
        p.add_argument("--limit", type=int, default=None, help="at most N articles (testing a backfill)")
        p.add_argument("--allow-retired", action="store_true")
    p = sub.add_parser("calibrate")
    p.add_argument("--version", required=True)
    p.add_argument("--window-hours", type=float, default=72)
    p = sub.add_parser("activate")
    p.add_argument("key")
    p.add_argument("--duplicate-threshold", type=float)
    p.add_argument("--event-threshold", type=float)
    p = sub.add_parser("purge")
    p.add_argument("key")
    p.add_argument("--yes", action="store_true")
    args = parser.parse_args(argv)
    if getattr(args, "batch_size", 1) < 1 or (getattr(args, "limit", None) or 1) < 1:
        parser.error("--batch-size and --limit must be >= 1")
    logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"), format="%(asctime)s %(levelname)s %(name)s %(message)s")
    for noisy in ("sentence_transformers", "transformers", "huggingface_hub", "filelock", "urllib3", "httpx2", "httpx"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    engine, sessions = _sessions()
    try:
        handler = {"versions": cmd_versions, "coverage": cmd_coverage, "register": cmd_register,
                   "backfill": cmd_backfill, "rebuild": lambda s, a: cmd_backfill(s, a, rebuild=True),
                   "calibrate": cmd_calibrate, "activate": cmd_activate, "purge": cmd_purge}[args.cmd]
        try:
            return handler(sessions, args)
        except VersionError as exc:
            print(f"refused: {exc}", file=sys.stderr)
            return 2
    finally:
        engine.dispose()


if __name__ == "__main__":
    sys.exit(main())
