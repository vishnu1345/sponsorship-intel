"""Internal MS6 operator CLI and scheduled worker."""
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
from app.models import AdapterRun, AdapterState, EvidenceRecord, PartnershipObservation, SponsorshipSignal, SignalEvidence
from app.partnerships.adapter import PartnershipAdapter
from app.partnerships.policy import KEY, Settings
from app.partnerships.store import maintenance, withdraw_page
from app.recruitment.config import get_recruitment_settings
from app.recruitment.runtime import public_gateways


def output(value):
    print(json.dumps(value, default=str, indent=2), flush=True)


def inspect(s, settings, command):
    state = s.get(AdapterState, KEY)
    if command == "status":
        runs = list(s.scalars(select(AdapterRun).where(AdapterRun.adapter_key == KEY).order_by(AdapterRun.started_at.desc()).limit(10)))
        return {"grants": {k: {"name": g.name, "kind": g.kind, "paths": g.paths} for k, g in settings.partnership_sources.items()},
                "enabled": bool(state and state.enabled), "quota_used": state.quota_used if state else 0,
                "runs": [{"at": r.started_at, "status": r.status, "metrics": r.metrics, "reason": r.error} for r in runs],
                "deferred_urls": len(state.checkpoint.get("defer", {})) if state else 0,
                "deferred_domains": state.checkpoint.get("domain_defer", {}) if state else {},
                "recent_failures": [row for row in state.checkpoint.get("failures", {}).values()
                    if settings.grant(row["url"])] if state else []}
    q = select(PartnershipObservation, EvidenceRecord, SponsorshipSignal, SignalEvidence).join(EvidenceRecord,
        EvidenceRecord.id == PartnershipObservation.evidence_id).join(SponsorshipSignal, SponsorshipSignal.id == PartnershipObservation.signal_id).join(SignalEvidence,
        (SignalEvidence.signal_id == SponsorshipSignal.id) & (SignalEvidence.evidence_id == EvidenceRecord.id)).where(
            EvidenceRecord.adapter_key == KEY, ~EvidenceRecord.is_synthetic, PartnershipObservation.revision == EvidenceRecord.revision)
    rows = []
    for obs, ev, sig, link in s.execute(q.order_by(EvidenceRecord.last_observed_at.desc()).limit(200)):
        grant = settings.grant(ev.canonical_url)
        if not grant or grant.name != obs.publisher_name or grant.kind != obs.publisher_kind or ev.verification_status not in ("verified", "unverified"):
            continue
        if command == "cases" and obs.kind != "case" or command == "programs" and obs.kind != "program":
            continue
        rows.append({"evidence_id": ev.id, "signal_id": sig.id, "publisher": obs.publisher_name, "publisher_kind": obs.publisher_kind,
                     "brand": obs.brand_name, "brand_id": sig.brand_id, "identity": sig.identity_status, "url": ev.canonical_url,
                     "observed_at": ev.last_observed_at, "status": sig.lifecycle, "availability": obs.availability,
                     "effective_availability": sig.availability, "compensation_model": obs.compensation_model,
                     "shared_compensation": sig.compensation_type, "eligibility": sig.creator_eligibility,
                     "relationship": obs.relationship_id, "details": obs.details, "quote": link.quote,
                     "revalidation": ev.meta.get("partnership_next"), "failures": ev.meta.get("partnership_failures", 0)})
    return rows


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="cmd", required=True)
    for cmd in ("enable", "disable", "status", "programs", "cases", "observations", "prune"):
        sub.add_parser(cmd)
    sub.add_parser("run").add_argument("--repeat", action="store_true")
    sub.add_parser("worker").add_argument("--once", action="store_true")
    sub.add_parser("remove").add_argument("evidence_id", type=UUID)
    args = parser.parse_args(argv)
    settings = Settings()
    engine = create_engine(normalize_database_url(get_recruitment_settings().database_url), pool_pre_ping=True, hide_parameters=True)
    sessions = sessionmaker(engine, expire_on_commit=False, autoflush=False)
    stop = threading.Event()
    adapter = PartnershipAdapter(settings, sessions, repeat=getattr(args, "repeat", False))
    registry.unregister(KEY)
    registry.register(adapter)
    fetcher, gateways = public_gateways(adapter.allows, stop, meter_robots=True)
    runner = AdapterRunner(sessions, gateways, stop=stop)
    try:
        if args.cmd == "run":
            report = runner.run(KEY)
            output({"status": report.status, "reason": report.reason, "metrics": report.metrics,
                    "domain_attempts": adapter.attempts, "trace": adapter.trace})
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
                stop.wait(settings.partnership_interval_seconds)
            return 0
        with sessions.begin() as s:
            if args.cmd in ("enable", "disable"):
                set_enabled(s, KEY, args.cmd == "enable", "MS6 operator")
            elif args.cmd in ("remove", "prune"):
                state = s.get(AdapterState, KEY, with_for_update=True)
                if state and state.lease_until and state.lease_until > datetime.now(UTC):
                    raise ValueError("adapter is running")
                if args.cmd == "prune":
                    maintenance(s, settings, datetime.now(UTC))
                else:
                    ev = s.get(EvidenceRecord, args.evidence_id, with_for_update=True)
                    if not ev or ev.adapter_key != KEY or ev.is_synthetic:
                        raise ValueError("unknown real MS6 evidence")
                    withdraw_page(s, ev, datetime.now(UTC), remove=True)
            else:
                output(inspect(s, settings, args.cmd))
    finally:
        adapter.close()
        fetcher.close()
        engine.dispose()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
