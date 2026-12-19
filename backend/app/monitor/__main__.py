"""Local internal website monitoring commands."""
import argparse
import json
import threading
from datetime import UTC, datetime, timedelta
from uuid import UUID

from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from app.db import normalize_database_url
from app.evidence.adapters import registry
from app.evidence.adapters.runner import AdapterRunner, set_enabled
from app.models import AdapterRun, AdapterState, MonitorChange, MonitorPage, SponsorshipSignal
from app.monitor.adapter import MonitorAdapter
from app.monitor.policy import KEY, Settings, verified_brands
from app.monitor.store import maintenance, remove_page
from app.recruitment.config import get_recruitment_settings
from app.recruitment.runtime import public_gateways


def output(value):
    print(json.dumps(value, default=str, indent=2), flush=True)


def inspect(s, settings, command, page_id=None):
    if command == "status":
        state = s.get(AdapterState, KEY)
        runs = list(s.scalars(select(AdapterRun).where(AdapterRun.adapter_key == KEY).order_by(AdapterRun.started_at.desc()).limit(10)))
        return {"granted_domains": settings.domains, "verified_domains": list(verified_brands(s, settings)),
                "enabled": bool(state and state.enabled), "quota_used": state.quota_used if state else 0,
                "runs": [{"at": r.started_at, "status": r.status, "metrics": r.metrics, "reason": r.error} for r in runs]}
    if command == "changes":
        rows = s.scalars(select(MonitorChange).where(~MonitorChange.is_synthetic).order_by(MonitorChange.observed_at.desc()).limit(100))
        return [{"page": r.page_id, "action": r.action, "key": r.item_key, "before": r.before, "after": r.after,
                 "previous": r.previous_observed_at, "observed": r.observed_at, "signal_topic": r.signal_topic} for r in rows]
    if command == "signals":
        rows = s.scalars(select(SponsorshipSignal).where(SponsorshipSignal.topic_key.startswith("monitor:"),
            ~SponsorshipSignal.is_synthetic).order_by(SponsorshipSignal.updated_at.desc()).limit(100))
        return [{"id": r.id, "brand": r.subject_name, "type": r.signal_type, "status": r.lifecycle,
                 "eligibility": r.creator_eligibility, "last_validated": r.last_validated_at, "topic": r.topic_key} for r in rows]
    q = select(MonitorPage).where(~MonitorPage.is_synthetic)
    if page_id:
        q = q.where(MonitorPage.id == page_id)
    pages = s.scalars(q.order_by(MonitorPage.domain, MonitorPage.url).limit(200))
    return [{"id": p.id, "domain": p.domain, "url": p.url, "kind": p.kind, "status": p.status, "http": p.http_status,
             "last_attempt": p.last_attempt_at, "last_success": p.last_success_at, "due": p.next_due_at,
             "failures": p.failures, "error": p.last_error, "etag": bool(p.etag), "last_modified": bool(p.last_modified),
             "fingerprint": p.fingerprint, "items": len(p.snapshot.get("items", {})),
             **({"snapshot": p.snapshot, "previous": p.previous_snapshot, "previous_observed": p.previous_observed_at} if page_id else {})} for p in pages]


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="cmd", required=True)
    for command in ("enable", "disable", "status", "pages", "changes", "signals", "prune"):
        sub.add_parser(command)
    sub.add_parser("run").add_argument("--repeat", action="store_true", help="repeat successful pages only, within existing budgets")
    sub.add_parser("worker").add_argument("--once", action="store_true")
    sub.add_parser("page").add_argument("id", type=UUID)
    sub.add_parser("remove").add_argument("id", type=UUID)
    schedule = sub.add_parser("schedule")
    schedule.add_argument("id", type=UUID)
    schedule.add_argument("minutes", type=int, choices=range(60, 10081), metavar="MINUTES")
    args = parser.parse_args(argv)
    settings = Settings()
    engine = create_engine(normalize_database_url(get_recruitment_settings().database_url), pool_pre_ping=True, hide_parameters=True)
    sessions = sessionmaker(engine, expire_on_commit=False, autoflush=False)
    stop = threading.Event()
    adapter = MonitorAdapter(settings, sessions, repeat=getattr(args, "repeat", False))
    registry.unregister(KEY)
    registry.register(adapter)
    fetcher, gateways = public_gateways(adapter.allows, stop, meter_robots=True)
    runner = AdapterRunner(sessions, gateways, stop=stop)
    try:
        if args.cmd == "run":
            report = runner.run(KEY)
            output({"status": report.status, "reason": report.reason, "metrics": report.metrics, "domain_attempts": adapter.attempts})
            return int(report.status == "failed")
        if args.cmd == "worker":
            from app.workers.rss_worker import install_signal_handlers, wait_until_ready
            install_signal_handlers(stop)
            if not wait_until_ready(engine, stop, 120):
                return 1
            while not stop.is_set():
                with sessions.begin() as s:
                    state = s.get(AdapterState, KEY, with_for_update=True)
                    if not state or not state.lease_until or state.lease_until <= datetime.now(UTC):
                        maintenance(s, settings, datetime.now(UTC))
                report = runner.run(KEY)
                output({"status": report.status, "reason": report.reason, "metrics": report.metrics})
                if args.once:
                    return int(report.status == "failed")
                stop.wait(settings.monitor_interval_seconds)
            return 0
        with sessions.begin() as s:
            if args.cmd in ("enable", "disable"):
                set_enabled(s, KEY, args.cmd == "enable", "MS5 operator")
            elif args.cmd == "prune":
                state = s.get(AdapterState, KEY, with_for_update=True)
                if state and state.lease_until and state.lease_until > datetime.now(UTC):
                    raise ValueError("adapter is running")
                maintenance(s, settings, datetime.now(UTC))
            elif args.cmd in ("schedule", "remove"):
                # Match the runner lock order: state before target.
                state = s.get(AdapterState, KEY, with_for_update=True)
                if state and state.lease_until and state.lease_until > datetime.now(UTC):
                    raise ValueError("adapter is running")
                p = s.get(MonitorPage, args.id, with_for_update=True)
                if not p or p.is_synthetic:
                    raise ValueError("unknown real monitor page")
                if args.cmd == "remove":
                    remove_page(s, p, datetime.now(UTC))
                else:
                    p.interval_minutes = args.minutes
                    p.next_due_at = (p.last_attempt_at or datetime.now(UTC)) + timedelta(minutes=args.minutes)
            else:
                output(inspect(s, settings, args.cmd, getattr(args, "id", None)))
    finally:
        fetcher.close()
        engine.dispose()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
