"""RSS crawler worker.

    python -m app.workers.rss_worker            # scheduled: one cycle every RSS_CRAWL_INTERVAL_SECONDS
    python -m app.workers.rss_worker --once     # one cycle now, then exit
    python -m app.workers.rss_worker --once --force   # ignore per-source minimum interval/backoff

Waits for PostgreSQL and for the database to be at the Alembic head revision before crawling.
SIGTERM/SIGINT stop it gracefully: the current source finishes (bounded by HTTP timeouts),
remaining sources are left for the next run, sleeps are interrupted immediately.
Exit codes (--once): 0 cycle ran, 75 another crawler held the lock, 1 startup failure.
"""

import argparse
import logging
import os
import signal
import sys
import threading
import time
from pathlib import Path

from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import sessionmaker

from app import jobs
from app.crawler.config import CrawlerSettings, get_crawler_settings
from app.crawler.logfmt import kv
from app.crawler.content import ContentService
from app.crawler.service import RssCrawler
from app.db import normalize_database_url

logger = logging.getLogger("app.workers.rss_worker")

ALEMBIC_INI = Path(__file__).resolve().parents[2] / "alembic.ini"
EXIT_LOCKED = 75


def configure_logging() -> None:
    logging.basicConfig(
        level=os.environ.get("LOG_LEVEL", "INFO").upper(),
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
        stream=sys.stdout,
    )
    # httpx/httpcore log full request URLs (incl. query strings) at INFO/DEBUG: keep them quiet.
    for noisy in ("httpx", "httpx2", "httpcore"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


def expected_head() -> str | None:
    return ScriptDirectory.from_config(Config(str(ALEMBIC_INI))).get_current_head()


def wait_until_ready(engine: Engine, stop: threading.Event, timeout: float, poll: float = 2.0) -> bool:
    """Wait for the database to accept connections and be migrated to the Alembic head."""
    head = expected_head()
    deadline = time.monotonic() + timeout
    while not stop.is_set():
        try:
            with engine.connect() as conn:
                current = conn.scalar(text("SELECT version_num FROM alembic_version"))
            if current == head:
                logger.info(kv("worker.ready", alembic_revision=current))
                return True
            reason = f"database at revision {current}, waiting for {head}"
        except SQLAlchemyError as exc:
            reason = f"database not ready ({type(exc).__name__})"
        if time.monotonic() >= deadline:
            logger.error(kv("worker.not_ready", reason=reason, timeout_s=timeout))
            return False
        logger.info(kv("worker.waiting", reason=reason))
        stop.wait(poll)
    return False


def install_signal_handlers(stop: threading.Event) -> None:
    def handler(signum: int, _frame: object) -> None:
        logger.info(kv("worker.signal", signal=signal.Signals(signum).name, action="graceful shutdown"))
        stop.set()

    signal.signal(signal.SIGTERM, handler)
    signal.signal(signal.SIGINT, handler)


def _crawl_job(crawler: RssCrawler, params: dict):
    cycle = crawler.run_cycle(force=bool(params.get("force")))
    if cycle is None:
        return None, "busy", None
    by_status: dict[str, int] = {}
    for r in cycle.results:
        by_status[r.status] = by_status.get(r.status, 0) + 1
    result = {"sources_crawled": len(cycle.results), "not_due": cycle.not_due, "by_status": by_status,
              "articles_inserted": sum(r.articles_inserted for r in cycle.results),
              "duplicates_skipped": sum(r.duplicates_skipped for r in cycle.results), "interrupted": cycle.interrupted}
    if cycle.results and all(r.status == "failed" for r in cycle.results):
        return result, "run_failed", None
    return result, None, None


def _content_job(content: ContentService, params: dict):
    limit = params.get("limit")
    report = content.run_cycle(limit=int(limit) if isinstance(limit, int) else None)
    if report.status == "busy":
        return None, "busy", None
    return report.as_dict(), None, None


def _enrich(content: ContentService) -> None:
    """Full-text enrichment after a crawl cycle (Phase 15C); failures never stop the crawler."""
    try:
        content.run_cycle()
    except Exception:
        logger.exception(kv("content.cycle.error"))


def run(settings: CrawlerSettings, *, once: bool, force: bool, stop: threading.Event) -> int:
    engine = create_engine(normalize_database_url(settings.database_url), pool_pre_ping=True,
                           hide_parameters=True, pool_size=2, max_overflow=2)
    crawler: RssCrawler | None = None
    try:
        if not wait_until_ready(engine, stop, settings.rss_startup_timeout_seconds):
            return 0 if stop.is_set() else 1
        sessions = sessionmaker(bind=engine, expire_on_commit=False, autoflush=False)
        crawler = RssCrawler(sessions, settings, stop_event=stop)
        content = ContentService(sessions, settings, fetcher=crawler._fetcher, stop=stop)
        if once:
            cycle = crawler.run_cycle(force=force)
            _enrich(content)
            return 0 if cycle is not None else EXIT_LOCKED
        logger.info(kv("worker.scheduled", interval_s=settings.rss_crawl_interval_seconds))
        while not stop.is_set():
            try:
                crawler.run_cycle(force=force)
            except Exception:  # e.g. database briefly unavailable: log and try next interval
                logger.exception(kv("crawl.cycle.error"))
            _enrich(content)
            # Sleeps in short slices; queued admin `crawl` / `content_fetch` jobs run between slices (same loop:
            # never overlaps the schedule).
            jobs.wait_and_run(stop, settings.rss_crawl_interval_seconds, crawler._sessions,
                              {"crawl": lambda params: _crawl_job(crawler, params),
                               "content_fetch": lambda params: _content_job(content, params)})
        return 0
    finally:
        if crawler is not None:
            crawler.close()
        engine.dispose()
        logger.info(kv("worker.stopped"))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.workers.rss_worker", description=__doc__.splitlines()[0])
    parser.add_argument("--once", action="store_true", help="run a single crawl cycle and exit")
    parser.add_argument("--force", action="store_true",
                        help="crawl every active RSS source now, ignoring the per-source minimum interval/backoff")
    args = parser.parse_args(argv)
    configure_logging()
    stop = threading.Event()
    install_signal_handlers(stop)
    try:
        settings = get_crawler_settings()
    except Exception as exc:  # pydantic ValidationError: report field names, not values
        logger.error(kv("worker.config_error", error=type(exc).__name__, detail=str(exc).splitlines()[0]))
        return 1
    return run(settings, once=args.once, force=args.force, stop=stop)


if __name__ == "__main__":
    sys.exit(main())
