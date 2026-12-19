"""MS4 internal operator commands."""
import argparse
import json
import threading
from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from app.db import normalize_database_url
from app.evidence.adapters import registry
from app.evidence.adapters.runner import AdapterRunner, set_enabled
from app.models import AdapterRun, AdapterState, EvidenceRecord, Source
from app.normalization import normalize_country_code
from app.recruitment.config import get_recruitment_settings
from app.recruitment.runtime import public_gateways
from app.reverse.adapter import PublicAdapter
from app.reverse.graph import discover
from app.reverse.jobs import prune, scan_news
from app.reverse.policy import KEY, Settings, permitted


def output(value):
    print(json.dumps(value, default=str, indent=2), flush=True)


def coverage(s, settings, now):
    from app.models import ReverseAttribution, SignalEvidence, SponsorshipSignal
    state = s.get(AdapterState, KEY)
    last = s.scalar(select(AdapterRun).where(AdapterRun.adapter_key == KEY).order_by(AdapterRun.started_at.desc()).limit(1))
    q = (select(EvidenceRecord, SponsorshipSignal, SignalEvidence.quote, ReverseAttribution.relationship_id)
         .join(SignalEvidence, SignalEvidence.evidence_id == EvidenceRecord.id)
         .join(SponsorshipSignal, SponsorshipSignal.id == SignalEvidence.signal_id)
         .outerjoin(ReverseAttribution, (ReverseAttribution.signal_id == SponsorshipSignal.id)
                    & (ReverseAttribution.evidence_id == EvidenceRecord.id))
         .where(SponsorshipSignal.topic_key.startswith("reverse:"), ~EvidenceRecord.is_synthetic,
                EvidenceRecord.publisher_key.in_(list(settings.grants)))
         .order_by(EvidenceRecord.last_observed_at.desc()).limit(100))
    observations = []
    for ev, sig, quote, rid in s.execute(q):
        if not permitted(ev, settings, now) or not quote or quote not in ev.observed_text:
            continue
        if ev.adapter_key == "news_rss" and not s.scalar(select(Source.is_active).where(Source.id == ev.source_id)):
            continue
        observations.append(dict(url=ev.canonical_url, publisher=ev.publisher_key, observed=ev.last_observed_at,
                                 brand=sig.subject_name, identity=sig.identity_status, quote=quote, relationship=rid))
    return {"grants": settings.grants, "enabled": bool(state and state.enabled),
            "last_run": last.metrics if last else {}, "observations": observations}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="cmd", required=True)
    for command in ("enable", "disable", "run", "coverage", "prune"):
        sub.add_parser(command)
    sub.add_parser("worker").add_argument("--once", action="store_true")
    news = sub.add_parser("news")
    news.add_argument("--limit", type=int, default=50)
    for command in ("review", "investigate"):
        subcmd = sub.add_parser(command)
        subcmd.add_argument("user_id", type=UUID)
        if command == "review":
            subcmd.add_argument("--country", type=normalize_country_code,
                                help="explicit creator-location comparison scenario; default unknown")
    args = parser.parse_args(argv)
    st = Settings()
    engine = create_engine(normalize_database_url(get_recruitment_settings().database_url), hide_parameters=True)
    sessions = sessionmaker(engine, expire_on_commit=False, autoflush=False)
    stop = threading.Event()
    adapter = PublicAdapter(st, sessions, user_id=getattr(args, "user_id", None))
    registry.unregister(KEY)
    registry.register(adapter)
    fetcher, factory = public_gateways(adapter.allows, stop, meter_robots=True)
    runner = AdapterRunner(sessions, factory, stop=stop)
    try:
        if args.cmd in ("run", "investigate"):
            result = runner.run(KEY)
            output({"status": result.status, "reason": result.reason, "metrics": result.metrics, "trace": adapter.trace})
            return int(result.status == "failed")
        if args.cmd == "worker":
            from app.workers.rss_worker import install_signal_handlers, wait_until_ready
            install_signal_handlers(stop)
            if not wait_until_ready(engine, stop, 120):
                return 1
            while not stop.is_set():
                with sessions.begin() as s:
                    prune(s, st, datetime.now(UTC))
                result = runner.run(KEY)
                output({"status": result.status, "reason": result.reason})
                if args.once:
                    return int(result.status == "failed")
                stop.wait(st.reverse_interval_seconds)
            return 0
        with sessions.begin() as s:
            if args.cmd in ("enable", "disable"):
                set_enabled(s, KEY, args.cmd == "enable", "MS4 operator")
            elif args.cmd == "review":
                output(discover(s, args.user_id, st, country=args.country))
            elif args.cmd == "news":
                output(scan_news(s, st, limit=args.limit))
            elif args.cmd == "coverage":
                output(coverage(s, st, datetime.now(UTC)))
            else:
                output({"removed": prune(s, st, datetime.now(UTC))})
    finally:
        adapter.close()
        fetcher.close()
        engine.dispose()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
