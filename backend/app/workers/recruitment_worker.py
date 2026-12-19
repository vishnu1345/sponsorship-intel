"""Scheduled recruitment discovery (opt-in; compose profile `recruitment`).

    python -m app.workers.recruitment_worker --once     # one budgeted run, then exit
    python -m app.workers.recruitment_worker            # a run every RECRUITMENT_INTERVAL_SECONDS

Runs the `recruitment_discovery` adapter through the shared AdapterRunner, so the master switch EVIDENCE_ADAPTERS_ENABLED,
the per-adapter enable flag (disabled by default), the lease, daily quota, per-run budgets and failure back-off all apply.
SIGTERM stops gracefully between items."""

from __future__ import annotations

import argparse
import logging
import sys
import threading

from app.crawler.logfmt import kv
from app.workers.rss_worker import configure_logging, install_signal_handlers, wait_until_ready

logger = logging.getLogger("app.workers.recruitment_worker")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m app.workers.recruitment_worker")
    ap.add_argument("--once", action="store_true")
    args = ap.parse_args(argv)
    configure_logging()
    stop = threading.Event()
    install_signal_handlers(stop)
    from app.recruitment.adapter import KEY
    from app.recruitment.config import get_recruitment_settings
    from app.recruitment.runtime import build

    try:
        st = get_recruitment_settings()
    except Exception as exc:
        logger.error(kv("worker.config_error", error=type(exc).__name__))
        return 1
    if not st.database_url:
        logger.error("worker.database_not_configured")
        return 1
    engine, _sessions, runner, adapter, fetcher = build(st, stop=stop)
    try:
        if not wait_until_ready(engine, stop, timeout=120):
            return 1
        while not stop.is_set():
            try:
                rep = runner.run(KEY)
                logger.info(kv("recruitment.run", status=rep.status, reason=rep.reason, **{k: v for k, v in rep.metrics.items() if isinstance(v, int)}))
            except Exception:
                logger.error("recruitment.run.error")
                if args.once:
                    return 1
            if args.once:
                return int(rep.status == "failed")
            stop.wait(st.recruitment_interval_seconds)
        return 0
    finally:
        adapter.close()
        fetcher.close()
        engine.dispose()


if __name__ == "__main__":
    sys.exit(main())
