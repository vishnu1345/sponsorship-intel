"""Opt-in integration test with a REAL local model (Ollama). Skipped unless RUN_LLM_TESTS=1.

    docker compose --profile llm up -d ollama && docker compose exec ollama ollama pull qwen3:1.7b
    docker compose --profile agent run --rm -e RUN_LLM_TESTS=1 discovery-agent pytest -v tests/test_agent_llm.py

Uses SYNTHETIC fixtures in the _test database only. A small model may or may not find the
finding; the test asserts the safety properties that must hold either way: the run terminates
within budget, every step is traced, and anything stored passed evidence validation."""

from __future__ import annotations

import os

import pytest
from sqlalchemy import select

from app.agents.llm.ollama import OllamaProvider
from app.agents.orchestrator import DiscoveryAgent
from app.agents.search import DisabledSearchProvider
from app.db import get_sessionmaker
from app.models import AgentToolCall, DiscoveryCandidate, DiscoveryEvidence
from tests.agent_helpers import EMB_MODEL, EMB_REV, LAUNCH_SUMMARY, LAUNCH_TITLE, agent_settings, launch_fixture

pytestmark = pytest.mark.skipif(os.environ.get("RUN_LLM_TESTS") != "1", reason="set RUN_LLM_TESTS=1 (needs Ollama)")


def test_real_model_run_is_bounded_traced_and_evidence_backed():
    launch_fixture()
    settings = agent_settings(llm_provider="ollama", agent_max_runtime_seconds=600)
    provider = OllamaProvider(os.environ.get("OLLAMA_BASE_URL", "http://ollama:11434"),
                              os.environ.get("OLLAMA_MODEL", "qwen3:1.7b"), timeout=300)
    agent = DiscoveryAgent(get_sessionmaker(), settings, provider, DisabledSearchProvider(),
                           embedding_model=EMB_MODEL, embedding_revision=EMB_REV)
    try:
        report = agent.run()
    finally:
        provider.close()
    print(f"\nstatus={report.status} reason={report.termination_reason}")
    for step in report.steps:
        print(f"  {step.sequence}. {step.tool_name} {step.status}: {step.summary}")
    assert report.status in ("completed", "no_finding", "budget_exhausted", "failed")
    assert report.counters.model_calls <= settings.agent_max_iterations
    assert report.counters.tool_calls <= settings.agent_max_tool_calls
    with get_sessionmaker()() as s:
        assert len(s.scalars(select(AgentToolCall).where(AgentToolCall.agent_run_id == report.run_id)).all()) \
            == len(report.steps)
        candidates = s.scalars(select(DiscoveryCandidate)).all()
        assert len(candidates) <= 1
        for cand in candidates:
            assert cand.sponsorship_confirmed is False and cand.status == "pending_review"
            for ev in s.scalars(select(DiscoveryEvidence).where(DiscoveryEvidence.candidate_id == cand.id)):
                assert ev.excerpt.casefold() in f"{LAUNCH_TITLE}\n{LAUNCH_SUMMARY}".casefold()
