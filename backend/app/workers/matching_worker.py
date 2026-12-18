"""Matching worker: scores accepted events for onboarded creators and upserts their leads (Phase 9).

    python -m app.workers.matching_worker                     # scheduled: one run now, then every MATCHING_INTERVAL_SECONDS
    python -m app.workers.matching_worker --once              # one full reconciliation run
    python -m app.workers.matching_worker --once --creator-id <creator-profile-id>   # one creator (internal testing)
    python -m app.workers.matching_worker --once --event-id <event-id>               # one (new/updated) event, all creators

Between scheduled runs the worker also processes creator match requests (Phase 15D: onboarding and profile
edits, coalesced; see app.matching.requests) every JOB_POLL_SECONDS. A full run reconciles everything that can change a lead (new/updated profiles, newly accepted or rejected
events, expiry, a new scoring version), so no event bus is needed. One run at a time: pg_try_advisory_lock on a
dedicated connection; a second --once exits 75 and touches nothing. Exit codes: 0 completed, 2 partial (some
creators failed), 1 failed or not ready, 75 locked.
"""

from __future__ import annotations

import argparse
import logging
import sys
import threading
import uuid

from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from app import jobs
from app.crawler.logfmt import kv
from app.db import normalize_database_url
from app.embeddings.client import HttpDocumentEmbedder
from app.matching.requests import process_due
from app.matching.service import MATCHING_LOCK_KEY, MatchingService
from app.matching.settings import MatchingSettings
from app.workers.rss_worker import EXIT_LOCKED, configure_logging, install_signal_handlers, wait_until_ready

logger = logging.getLogger("app.workers.matching_worker")
EXIT = {"completed": 0, "partial": 2, "failed": 1}


def build_embedder(settings: MatchingSettings):
    if not settings.query_embedding_url:
        return None
    return HttpDocumentEmbedder(settings.query_embedding_url, timeout=settings.matching_embedding_timeout_seconds)


def run_locked(engine, service: MatchingService, **kwargs) -> int:
    with engine.connect() as conn:
        if not conn.scalar(text("SELECT pg_try_advisory_lock(:k)"), {"k": MATCHING_LOCK_KEY}):
            logger.warning(kv("matching.run.skipped", reason="another matching run holds the lock"))
            conn.rollback()
            return EXIT_LOCKED
        conn.commit()
        try:
            return EXIT[service.run(**kwargs).status]
        finally:
            conn.execute(text("SELECT pg_advisory_unlock(:k)"), {"k": MATCHING_LOCK_KEY})
            conn.commit()


def _rescore_job(engine, service: MatchingService):
    with engine.connect() as conn:
        if not conn.scalar(text("SELECT pg_try_advisory_lock(:k)"), {"k": MATCHING_LOCK_KEY}):
            conn.rollback()
            return None, "busy", None
        conn.commit()
        try:
            report = service.run(trigger="manual")
        finally:
            conn.execute(text("SELECT pg_advisory_unlock(:k)"), {"k": MATCHING_LOCK_KEY})
            conn.commit()
    result = report.counts() | {"status": report.status}
    if report.status == "failed":
        return result, "run_failed", "; ".join(report.errors[:2])
    return result, None, None


def run(settings: MatchingSettings, *, once: bool, stop: threading.Event, creator_id: uuid.UUID | None = None,
        event_id: uuid.UUID | None = None, embedder=None) -> int:
    engine = create_engine(normalize_database_url(settings.database_url), pool_pre_ping=True, hide_parameters=True,
                           pool_size=2, max_overflow=2)
    embedder = embedder if embedder is not None else build_embedder(settings)
    try:
        if not wait_until_ready(engine, stop, settings.matching_startup_timeout_seconds):
            return 0 if stop.is_set() else 1
        service = MatchingService(sessionmaker(bind=engine, expire_on_commit=False, autoflush=False), embedder)
        if not once:
            from app.providers import register_startup

            register_startup(service.sessions, "matching-worker", embeddings_url=settings.query_embedding_url or "")
        kwargs = {"trigger": "creator" if creator_id else "event" if event_id else ("manual" if once else "scheduled"),
                  "creator_ids": [creator_id] if creator_id else None, "event_ids": [event_id] if event_id else None}
        if once:
            return run_locked(engine, service, **kwargs)
        logger.info(kv("worker.scheduled", interval_s=settings.matching_interval_seconds))
        while not stop.is_set():
            try:
                run_locked(engine, service, **kwargs)
            except Exception:
                logger.exception(kv("matching.cycle.error"))
            # Queued admin `rescore` jobs run between sleep slices (same loop: never overlaps the scheduled run).
            jobs.wait_and_run(stop, settings.matching_interval_seconds, service.sessions, "rescore",
                              lambda params: _rescore_job(engine, service),
                              tick=lambda: process_due(engine, service.sessions, service, settings, MATCHING_LOCK_KEY))
        return 0
    finally:
        close = getattr(embedder, "close", None)
        if close:
            close()
        engine.dispose()
        logger.info(kv("worker.stopped"))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.workers.matching_worker", description=__doc__.splitlines()[0])
    parser.add_argument("--once", action="store_true", help="run once and exit")
    target = parser.add_mutually_exclusive_group()
    target.add_argument("--creator-id", type=uuid.UUID, help="score one creator profile (internal testing)")
    target.add_argument("--event-id", type=uuid.UUID, help="score one event for every eligible creator")
    args = parser.parse_args(argv)
    if (args.creator_id or args.event_id) and not args.once:
        parser.error("--creator-id / --event-id require --once")
    configure_logging()
    stop = threading.Event()
    install_signal_handlers(stop)
    try:
        settings = MatchingSettings()  # type: ignore[call-arg]
    except Exception as exc:
        logger.error(kv("worker.config_error", error=type(exc).__name__))
        return 1
    return run(settings, once=args.once, stop=stop, creator_id=args.creator_id, event_id=args.event_id)


if __name__ == "__main__":
    sys.exit(main())
