"""Internal YouTube discovery and maintenance commands."""

import argparse
import json
import logging
import threading
from datetime import UTC, datetime

from sqlalchemy import create_engine, select, text
from sqlalchemy.orm import sessionmaker

from app.agents.llm import LLMError
from app.agents.llm.factory import build_gemini
from app.agents.llm.usage import usage_today
from app.db import normalize_database_url
from app.evidence.adapters import registry
from app.evidence.adapters.runner import AdapterRunner, set_enabled
from app.models import AdapterState, YouTubeQuota
from app.workers.rss_worker import configure_logging, install_signal_handlers, wait_until_ready
from app.youtube.adapter import CHANNEL, YouTubeAdapter
from app.youtube.config import Settings
from app.youtube.provider import DataAPI
from app.youtube.retention import KEY, RETENTION, prune, remove_channel

logger = logging.getLogger(__name__)


def status(s):
    return {
        "enabled": bool((state := s.get(AdapterState, KEY)) and state.enabled),
        "quota": [dict(row) for row in s.execute(select(YouTubeQuota.__table__).order_by(
            YouTubeQuota.day.desc()).limit(30)).mappings()],
        "gemini_today": [row for row in usage_today(s) if row["purpose"] == "youtube"],
    }


def observations(s):
    return [dict(row) for row in s.execute(text("""
        SELECT e.canonical_url, e.title, e.published_at, e.last_observed_at, e.meta,
               g.subject_name, g.signal_type, g.identity_status, g.brand_id, g.compensation_type,
               g.creator_eligibility, l.quote,
               (SELECT jsonb_agg(jsonb_build_object('brand_id', r.brand_id, 'type', r.relationship_type,
                                                   'retained_observations', r.observation_count))
                FROM relationship_evidence re JOIN brand_creator_relationships r ON r.id = re.relationship_id
                WHERE re.evidence_id = e.id AND r.brand_id = g.brand_id) relationships
        FROM evidence_records e LEFT JOIN signal_evidence l ON l.evidence_id=e.id
        LEFT JOIN sponsorship_signals g ON g.id=l.signal_id
        WHERE e.adapter_key=:key AND NOT e.is_synthetic AND e.last_observed_at > :cutoff
        ORDER BY e.last_observed_at DESC LIMIT 200
    """), {"key": KEY, "cutoff": datetime.now(UTC) - RETENTION}).mappings()]


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("enable", "disable", "run", "worker", "status", "observations", "prune"):
        commands.add_parser(name)
    commands.add_parser("remove-channel").add_argument("channel")
    args = parser.parse_args(argv)
    st = Settings()
    if args.command == "enable" and not (st.youtube_use_approved and st.youtube_api_key.get_secret_value()):
        parser.error("live discovery requires YOUTUBE_API_KEY and documented approval for this use")
    if args.command == "remove-channel" and not CHANNEL.fullmatch(args.channel):
        parser.error("expected a YouTube channel ID")

    if not st.database_url:
        parser.error("DATABASE_URL is required")
    engine = create_engine(normalize_database_url(st.database_url), pool_pre_ping=True, hide_parameters=True)
    sessions = sessionmaker(bind=engine, expire_on_commit=False, autoflush=False)
    if args.command in ("status", "observations"):
        try:
            with sessions() as s:
                data = status(s) if args.command == "status" else observations(s)
                print(json.dumps(data, default=str, indent=2))
            return 0
        finally:
            engine.dispose()
    provider = DataAPI(st, sessions)
    llm = None
    stop = threading.Event()
    try:
        if st.youtube_use_approved and st.youtube_gemini_approved and st.youtube_llm_calls:
            try:
                llm = build_gemini("youtube", sessions=sessions)
            except (LLMError, ValueError):
                logger.info("YouTube Gemini fallback unavailable")
        registry.unregister(KEY)
        registry.register(YouTubeAdapter(st, sessions, provider, llm=llm))
        if args.command in ("enable", "disable", "prune", "remove-channel"):
            with sessions() as s, s.begin():
                if args.command in ("enable", "disable"):
                    set_enabled(s, KEY, args.command == "enable")
                else:
                    s.get(AdapterState, KEY, with_for_update=True)
                    if args.command == "prune":
                        prune(s, datetime.now(UTC))
                    else:
                        remove_channel(s, args.channel)
            return 0
        configure_logging()
        install_signal_handlers(stop)
        if not wait_until_ready(engine, stop, timeout=120):
            return 1
        runner = AdapterRunner(sessions, lambda *args, **kwargs: None, stop=stop)
        while not stop.is_set():
            with sessions() as s, s.begin():
                s.get(AdapterState, KEY, with_for_update=True)
                prune(s, datetime.now(UTC))
            if st.youtube_use_approved and st.youtube_api_key.get_secret_value():
                report = runner.run(KEY)
                print(json.dumps(vars(report), default=str), flush=True)
                failed = report.status == "failed"
            else:
                print(json.dumps({"status": "skipped", "reason": "youtube_credentials_or_use_approval_missing"}), flush=True)
                failed = False
            if args.command == "run":
                return int(failed)
            stop.wait(st.youtube_interval_seconds)
        return 0
    finally:
        if llm:
            llm.close()
        provider.close()
        engine.dispose()


if __name__ == "__main__":
    raise SystemExit(main())
