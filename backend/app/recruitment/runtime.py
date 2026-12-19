"""Shared wiring for the CLI and the scheduled worker: engine, sessions, safe-fetch gateway factory, runner."""

from __future__ import annotations

import threading

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.crawler.config import get_crawler_settings
from app.crawler.fetch import FeedFetcher
from app.crawler.robots import RobotsPolicy
from app.db import normalize_database_url
from app.evidence.adapters.base import SafeFetchGateway
from app.evidence.adapters.runner import AdapterRunner
from app.evidence.config import get_evidence_settings
from app.recruitment.adapter import Deps, allowed_page, register_adapter
from app.recruitment.config import RecruitmentSettings, get_recruitment_settings


def build(settings: RecruitmentSettings | None = None, *, stop: threading.Event | None = None):
    """(engine, sessions, runner, adapter, fetcher). The fetcher is the existing SSRF-safe FeedFetcher."""
    st = settings or get_recruitment_settings()
    engine = create_engine(normalize_database_url(st.database_url), pool_pre_ping=True, hide_parameters=True)
    sessions = sessionmaker(bind=engine, expire_on_commit=False, autoflush=False)
    cs = get_crawler_settings()
    cs = cs.model_copy(update={"rss_per_host_delay_seconds": max(cs.rss_per_host_delay_seconds, 5.0)})
    fetcher = FeedFetcher(cs, should_stop=(stop.is_set if stop else (lambda: False)))
    adapter = register_adapter(Deps(settings=st, sessions=sessions))

    def gateways(spec, max_requests=None):
        robots = RobotsPolicy(fetcher, cs.rss_user_agent, strict=True)
        return SafeFetchGateway(fetcher, robots, spec, max_requests=max_requests,
                                count_http_attempts=True, url_allowed=allowed_page)

    runner = AdapterRunner(sessions, gateways, settings=get_evidence_settings(), stop=stop)
    return engine, sessions, runner, adapter, fetcher
