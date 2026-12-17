"""Worker entry point: readiness wait, --once mode, lock contention exit code."""

import threading

from sqlalchemy import text

from app.crawler.service import CRAWLER_LOCK_KEY
from app.db import get_engine
from app.workers import rss_worker
from tests.crawler_helpers import crawler_settings


def test_expected_head_matches_database():
    with get_engine().connect() as conn:
        assert conn.scalar(text("SELECT version_num FROM alembic_version")) == rss_worker.expected_head() == "0004"


def test_wait_until_ready_true_when_migrated():
    assert rss_worker.wait_until_ready(get_engine(), threading.Event(), timeout=5)


def test_wait_until_ready_gives_up_on_unreachable_database():
    from sqlalchemy import create_engine

    bad = create_engine("postgresql+psycopg://nobody:x@127.0.0.1:1/none", connect_args={"connect_timeout": 1})
    assert not rss_worker.wait_until_ready(bad, threading.Event(), timeout=0.1, poll=0.05)


def test_once_mode_runs_a_cycle_and_exits_zero():
    # No sources registered -> no network access; exercises engine setup/teardown and the cycle.
    assert rss_worker.run(crawler_settings(), once=True, force=False, stop=threading.Event()) == 0


def test_once_mode_reports_lock_contention():
    with get_engine().connect() as other:
        other.scalar(text("SELECT pg_advisory_lock(:k)"), {"k": CRAWLER_LOCK_KEY})
        try:
            code = rss_worker.run(crawler_settings(), once=True, force=False, stop=threading.Event())
        finally:
            other.execute(text("SELECT pg_advisory_unlock(:k)"), {"k": CRAWLER_LOCK_KEY})
            other.commit()
    assert code == rss_worker.EXIT_LOCKED


def test_scheduled_loop_stops_on_stop_event():
    stop = threading.Event()
    timer = threading.Timer(0.5, stop.set)
    timer.start()
    try:
        assert rss_worker.run(crawler_settings(rss_crawl_interval_seconds=60), once=False, force=False, stop=stop) == 0
    finally:
        timer.cancel()


def test_cli_parses_flags(monkeypatch):
    calls = {}

    def fake_run(settings, *, once, force, stop):
        calls.update(once=once, force=force)
        return 0

    monkeypatch.setattr(rss_worker, "run", fake_run)
    monkeypatch.setattr(rss_worker, "install_signal_handlers", lambda stop: None)
    monkeypatch.setattr(rss_worker, "configure_logging", lambda: None)
    rss_worker.get_crawler_settings.cache_clear()
    assert rss_worker.main(["--once", "--force"]) == 0
    assert calls == {"once": True, "force": True}
