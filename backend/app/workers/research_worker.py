"""Research worker (Phase 15C): plans and runs bounded research tasks continuously.

    python -m app.workers.research_worker          # scheduled: one cycle every RESEARCH_INTERVAL_SECONDS
    python -m app.workers.research_worker --once   # one cycle now (plans if due), then exit
    python -m app.workers.research_worker --once --plan   # force planning first

Each cycle: recover expired leases -> plan if due (advisory lock) -> claim and run up to
RESEARCH_TASKS_PER_CYCLE tasks (leases, retries, backoff). Queued admin jobs of kind research_plan run between
cycles. Without a search provider, search-based tasks end as 'skipped' and planning continues.
"""

import argparse
import logging
import threading

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app import jobs
from app.crawler.logfmt import kv
from app.db import normalize_database_url
from app.research.config import ResearchSettings, get_research_settings
from app.research.service import ResearchService
from app.workers.rss_worker import configure_logging, install_signal_handlers, wait_until_ready

logger = logging.getLogger("app.workers.research_worker")


def build_web(settings: ResearchSettings):
    from app.crawler.config import CrawlerSettings
    from app.crawler.fetch import FeedFetcher
    from app.crawler.robots import RobotsPolicy

    cs = CrawlerSettings(database_url=settings.database_url, rss_user_agent=settings.research_user_agent,
                         rss_max_retries=1, rss_max_response_bytes=settings.research_max_page_bytes)
    fetcher = FeedFetcher(cs)
    return fetcher, RobotsPolicy(fetcher, settings.research_user_agent)


def build_search(settings: ResearchSettings, sessions):
    if settings.search_provider == "disabled":
        return None
    from app.agents.search import build_search_provider

    return build_search_provider(settings, sessions=sessions)


def build_agent_builder(settings: ResearchSettings, search):
    """Optional: the existing bounded DiscoveryAgent on the local Ollama model or the hosted Gemini free tier
    (RESEARCH_AGENT_PROVIDER=ollama|gemini; hosted runs use public-only tools and the metered provider)."""
    if settings.research_agent_provider not in ("ollama", "gemini") or search is None:
        return None
    from app.agents.config import AgentSettings
    from app.agents.discovery_agent import build_query_embedder
    from app.agents.llm import build_provider
    from app.agents.orchestrator import DiscoveryAgent
    from app.embeddings.versions import get_active

    hosted = settings.research_agent_provider == "gemini"
    agent_settings = AgentSettings(llm_provider=settings.research_agent_provider,  # type: ignore[call-arg]
                                   agent_public_only=hosted)
    engine = create_engine(normalize_database_url(settings.database_url), pool_pre_ping=True, hide_parameters=True,
                           pool_size=1, max_overflow=1)
    sessions = sessionmaker(bind=engine, expire_on_commit=False)
    from app.agents.llm import LLMError

    try:  # one provider per worker: pacing and metering span all runs
        provider = build_provider(agent_settings, sessions=sessions, purpose="research_agent")
    except LLMError as exc:
        logger.warning(kv("research.agent.unavailable", provider=settings.research_agent_provider,
                          reason=exc.message))
        return None

    def build(brief: str):
        with sessions() as s:
            active = get_active(s)
        return DiscoveryAgent(sessions, agent_settings, provider, search,
                              embedding_model=active.model_name if active else "none",
                              embedding_revision=active.model_revision if active else "none",
                              query_embedder=build_query_embedder(agent_settings), task_brief=brief)
    build.provider = provider  # the research service checks its gate and remaining quota before each run
    return build


def _plan_job(service: ResearchService, params: dict):
    out = service.plan_if_due(force=True)
    if out.get("status") == "busy":
        return None, "busy", None
    return out, None, None


def run(settings: ResearchSettings, *, once: bool, force_plan: bool, stop: threading.Event) -> int:
    engine = create_engine(normalize_database_url(settings.database_url), pool_pre_ping=True, hide_parameters=True,
                           pool_size=2, max_overflow=2)
    fetcher = search = None
    try:
        if not wait_until_ready(engine, stop, 300):
            return 0 if stop.is_set() else 1
        sessions = sessionmaker(bind=engine, expire_on_commit=False, autoflush=False)
        from app.providers import register_startup

        register_startup(sessions, "research-worker", ollama=settings.research_agent_provider == "ollama",
                         gemini_purposes=("research_agent",) if settings.research_agent_provider == "gemini" else (),
                         search=settings.search_provider != "disabled")
        fetcher, robots = build_web(settings)
        search = build_search(settings, sessions)
        service = ResearchService(sessions, settings, search=search, fetcher=fetcher, robots=robots, stop=stop,
                                  agent_builder=build_agent_builder(settings, search))
        logger.info(kv("research.worker.start", search=getattr(search, "name", "disabled"),
                       interval_s=settings.research_interval_seconds))
        if once:
            report = service.run_cycle(force_plan=force_plan)
            logger.info(kv("research.once", **{k: v for k, v in report.as_dict().items() if not isinstance(v, dict)}))
            return 0
        while not stop.is_set():
            try:
                if settings.research_enabled:
                    service.run_cycle()
            except Exception:  # noqa: BLE001: database hiccup; next cycle retries
                logger.exception(kv("research.cycle.error"))
            factor = 1
            try:
                factor = service.idle_factor()
            except Exception:  # noqa: BLE001
                logger.exception(kv("research.idle_factor.error"))
            if factor > 1:
                logger.info(kv("research.idle_backoff", factor=factor,
                               reason="consecutive empty results (RESEARCH_EMPTY_STREAK_PAUSE)"))
            jobs.wait_and_run(stop, settings.research_interval_seconds * factor, sessions,
                              {"research_plan": lambda p: _plan_job(service, p)})
        return 0
    finally:
        for closable in (search, fetcher):
            close = getattr(closable, "close", None)
            if close:
                close()
        engine.dispose()


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.workers.research_worker", description=__doc__.splitlines()[0])
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--plan", action="store_true", help="force planning in this cycle")
    args = parser.parse_args(argv)
    configure_logging()
    stop = threading.Event()
    install_signal_handlers(stop)
    return run(get_research_settings(), once=args.once, force_plan=args.plan, stop=stop)


if __name__ == "__main__":
    raise SystemExit(main())
