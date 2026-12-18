"""Digest worker: generates due sponsorship digests and delivers their emails through the transactional outbox (Phase 11).

    python -m app.workers.digest_worker                 # scheduled: one tick every DIGEST_POLL_INTERVAL_SECONDS
    python -m app.workers.digest_worker --once          # one tick (generate due digests, recover, dispatch), then exit
    python -m app.workers.digest_worker --once --user-id <user-id> --force
                                                        # manual digest for one user now (ignores the schedule only;
                                                        # eligibility, cooldown and consent rules still apply)

Safe to run several instances: due preference rows and outbox rows are claimed with FOR UPDATE SKIP LOCKED.
SIGTERM/SIGINT: the item in flight finishes, unprocessed claims are released, sleeps are interrupted.
Default EMAIL_PROVIDER=console simulates (nothing is sent). Exit codes: 0 ok, 2 completed with item errors, 1 failed.
"""

from __future__ import annotations

import argparse
import logging
import sys
import threading
import uuid
from datetime import UTC, datetime

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.crawler.logfmt import kv
from app.db import normalize_database_url
from app.notifications import service
from app.notifications.config import DigestSettings
from app.notifications.providers import build_provider
from app.workers.rss_worker import configure_logging, install_signal_handlers, wait_until_ready

logger = logging.getLogger("app.workers.digest_worker")


def run(settings: DigestSettings, *, once: bool, stop: threading.Event, user_id: uuid.UUID | None = None,
        force: bool = False, provider=None) -> int:
    engine = create_engine(normalize_database_url(settings.database_url), pool_pre_ping=True, hide_parameters=True,
                           pool_size=2, max_overflow=2)
    try:
        if not wait_until_ready(engine, stop, settings.digest_startup_timeout_seconds):
            return 0 if stop.is_set() else 1
        sm = sessionmaker(bind=engine, expire_on_commit=False, autoflush=False)
        provider = provider or build_provider(settings)
        logger.info(kv("digest.provider", provider=provider.name))
        from app.providers import register_startup

        register_startup(sm, "digest-worker", email_provider=provider.name)
        if force:
            outcome = service.generate_now(sm, settings, user_id, datetime.now(UTC))
            logger.info(kv("digest.manual", outcome=outcome))
            report = service.TickReport()
            service.dispatch(sm, settings, provider, report, stop)
            logger.info(kv("digest.tick", **report.as_dict()))
            return 2 if report.errors else 0
        if once:
            report = service.tick(sm, settings, provider, stop=stop)
            logger.info(kv("digest.tick", **report.as_dict()))
            return 2 if report.errors else 0
        logger.info(kv("worker.scheduled", interval_s=settings.digest_poll_interval_seconds))
        while not stop.is_set():
            try:
                report = service.tick(sm, settings, provider, stop=stop)
                if any(report.as_dict().values()):
                    logger.info(kv("digest.tick", **report.as_dict()))
            except Exception as exc:  # e.g. database briefly unavailable
                logger.error(kv("digest.tick.error", error=type(exc).__name__))
            stop.wait(settings.digest_poll_interval_seconds)
        return 0
    finally:
        engine.dispose()
        logger.info(kv("worker.stopped"))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.workers.digest_worker", description=__doc__.splitlines()[0])
    parser.add_argument("--once", action="store_true", help="run one tick and exit")
    parser.add_argument("--user-id", type=uuid.UUID, help="user to generate a manual digest for (with --force)")
    parser.add_argument("--force", action="store_true", help="generate a digest now for --user-id, ignoring the schedule")
    args = parser.parse_args(argv)
    if args.force and not (args.once and args.user_id):
        parser.error("--force requires --once and --user-id")
    if args.user_id and not args.force:
        parser.error("--user-id requires --force")
    configure_logging()
    stop = threading.Event()
    install_signal_handlers(stop)
    try:
        settings = DigestSettings()  # type: ignore[call-arg]
    except Exception as exc:
        logger.error(kv("worker.config_error", error=type(exc).__name__, detail=str(exc).splitlines()[0]))
        return 1
    return run(settings, once=args.once, stop=stop, user_id=args.user_id, force=args.force)


if __name__ == "__main__":
    sys.exit(main())
