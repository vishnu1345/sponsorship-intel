"""Manual entry point for the outbound discovery agent.

    python -m app.agents.discovery_agent --once

Runs ONE bounded discovery run and exits. There is no scheduler: nothing runs automatically.
Exit codes: 0 completed or no_finding, 2 budget_exhausted, 1 failed, 75 another run in progress.
"""

from __future__ import annotations

import argparse
import logging
import sys

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.agents.config import AgentSettings
from app.db import normalize_database_url

EXIT = {"completed": 0, "no_finding": 0, "budget_exhausted": 2, "failed": 1}


def build_query_embedder(settings: AgentSettings):
    """Query embeddings come from the article-processor's internal endpoint; without it, search tools
    fall back to keyword search (reported in their results)."""
    if not settings.query_embedding_url:
        return None
    from app.embeddings.client import HttpQueryEmbedder

    return HttpQueryEmbedder(settings.query_embedding_url, timeout=settings.query_embedding_timeout_seconds)


def build_agent(settings: AgentSettings):
    from app.agents.llm import build_provider
    from app.agents.llm.mock import DemandProbePolicy
    from app.agents.orchestrator import DiscoveryAgent
    from app.agents.search import build_search_provider
    from app.embeddings.versions import get_active

    provider = DemandProbePolicy() if settings.llm_provider == "mock" else build_provider(settings)
    engine = create_engine(normalize_database_url(settings.database_url), pool_pre_ping=True, hide_parameters=True)
    sessions = sessionmaker(bind=engine, expire_on_commit=False)
    with sessions() as s:
        active = get_active(s)
    agent = DiscoveryAgent(sessions, settings, provider, build_search_provider(settings),
                           embedding_model=active.model_name if active else "none",
                           embedding_revision=active.model_revision if active else "none",
                           query_embedder=build_query_embedder(settings))
    return agent, engine


def print_report(report, out=None) -> None:
    out = out or sys.stdout
    print(f"run {report.run_id}: {report.status} ({report.termination_reason})", file=out)
    for step in report.steps:
        refs = f" refs={','.join(step.evidence_refs)}" if step.evidence_refs else ""
        print(f"  {step.sequence:>2}. {step.step_type:<14} {step.tool_name or '-':<28} {step.status:<15} "
              f"{step.summary}{refs}", file=out)
    c = report.counters
    print(f"model calls {c.model_calls}, tool calls {c.tool_calls}, invalid outputs {c.invalid_outputs}, "
          f"tokens in/out {c.input_tokens}/{c.output_tokens}", file=out)
    if report.candidate_id:
        print(f"candidate: {report.candidate_id} (pending review)", file=out)
    if report.decision_summary:
        print(f"summary: {report.decision_summary}", file=out)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run the outbound discovery agent once (manual only).")
    parser.add_argument("--once", action="store_true", required=True, help="run one bounded discovery run")
    parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    for noisy in ("httpx", "httpx2", "httpcore"):
        logging.getLogger(noisy).setLevel(logging.WARNING)  # would log full URLs
    from app.agents.orchestrator import AgentBusy

    settings = AgentSettings()  # type: ignore[call-arg]
    agent, engine = build_agent(settings)
    try:
        report = agent.run()
    except AgentBusy as exc:
        print(f"not started: {exc}", file=sys.stderr)
        return 75
    finally:
        for resource in (agent.provider, agent.query_embedder):
            close = getattr(resource, "close", None)
            if close:
                close()
        engine.dispose()
    print_report(report)
    return EXIT.get(report.status, 1)


if __name__ == "__main__":
    sys.exit(main())
