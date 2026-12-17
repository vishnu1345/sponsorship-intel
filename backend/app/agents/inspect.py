"""Read-side views of agent runs and discovery candidates, shared by the admin API and the CLI."""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import AgentRun, AgentToolCall, Brand, DiscoveryCandidate, DiscoveryEvidence


def _iso(value) -> str | None:
    return value.isoformat() if value else None


def run_view(run: AgentRun, steps: list[AgentToolCall] | None = None) -> dict[str, Any]:
    out = {
        "id": str(run.id), "agent_type": run.agent_type, "objective": run.objective, "status": run.status,
        "provider": run.provider, "model": run.model, "search_provider": run.search_provider, "budgets": run.budgets,
        "started_at": _iso(run.started_at), "finished_at": _iso(run.finished_at),
        "termination_reason": run.termination_reason, "decision_summary": run.decision_summary,
        "tool_call_count": run.tool_call_count, "model_call_count": run.model_call_count,
        "invalid_output_count": run.invalid_output_count, "input_tokens": run.input_tokens,
        "output_tokens": run.output_tokens,
        "estimated_cost": float(run.estimated_cost) if run.estimated_cost is not None else None,
        "error_message": run.error_message,
    }
    if steps is not None:
        out["trace"] = [{
            "sequence": t.sequence, "step_type": t.step_type, "tool_name": t.tool_name, "arguments": t.arguments,
            "rationale": t.rationale, "status": t.status, "result_summary": t.result_summary,
            "evidence_refs": t.evidence_refs, "duration_ms": t.duration_ms, "created_at": _iso(t.created_at),
        } for t in steps]
    return out


def candidate_view(c: DiscoveryCandidate, brand_name: str | None,
                   evidence: list[DiscoveryEvidence] | None = None) -> dict[str, Any]:
    out = {
        "id": str(c.id), "agent_run_id": str(c.agent_run_id), "status": c.status, "finding_kind": c.finding_kind,
        "brand_id": str(c.brand_id) if c.brand_id else None, "brand_name": brand_name,
        "brand_resolution": c.brand_resolution,
        "possible_brand_ids": [str(b) for b in c.possible_brand_ids] if c.possible_brand_ids else None,
        "proposed_brand_name": c.proposed_brand_name, "proposed_brand_website": c.proposed_brand_website,
        "title": c.title, "observed_fact": c.observed_fact, "signal_type": c.signal_type,
        "opportunity_hypothesis": c.opportunity_hypothesis,
        "relevant_creator_categories": c.relevant_creator_categories,
        "sponsorship_confirmed": c.sponsorship_confirmed, "event_id": str(c.event_id) if c.event_id else None,
        "event_date": c.event_date.date().isoformat() if c.event_date else None,
        "validation_notes": c.validation_notes, "review_notes": c.review_notes,
        "reviewed_at": _iso(c.reviewed_at), "created_at": _iso(c.created_at), "updated_at": _iso(c.updated_at),
    }
    if evidence is not None:
        out["evidence"] = [{
            "id": str(e.id), "evidence_type": e.evidence_type, "url": e.url, "normalized_url": e.normalized_url,
            "source_title": e.source_title, "article_id": str(e.article_id) if e.article_id else None,
            "source_id": str(e.source_id) if e.source_id else None, "published_at": _iso(e.published_at),
            "retrieved_at": _iso(e.retrieved_at), "excerpt": e.excerpt, "supports_claim": e.supports_claim,
            "agent_tool_call_id": str(e.agent_tool_call_id) if e.agent_tool_call_id else None,
        } for e in evidence]
    return out


def list_candidates(s: Session, status: str | None, limit: int, offset: int) -> tuple[list[dict], int]:
    q = select(DiscoveryCandidate, Brand.name).outerjoin(Brand, Brand.id == DiscoveryCandidate.brand_id)
    count = select(func.count()).select_from(DiscoveryCandidate)
    if status:
        q = q.where(DiscoveryCandidate.status == status)
        count = count.where(DiscoveryCandidate.status == status)
    rows = s.execute(q.order_by(DiscoveryCandidate.created_at.desc(), DiscoveryCandidate.id)
                     .limit(limit).offset(offset)).all()
    return [candidate_view(c, name) for c, name in rows], s.scalar(count) or 0


def get_candidate(s: Session, candidate_id: uuid.UUID) -> dict | None:
    row = s.execute(select(DiscoveryCandidate, Brand.name).outerjoin(Brand, Brand.id == DiscoveryCandidate.brand_id)
                    .where(DiscoveryCandidate.id == candidate_id)).first()
    if row is None:
        return None
    evidence = s.scalars(select(DiscoveryEvidence).where(DiscoveryEvidence.candidate_id == candidate_id)
                         .order_by(DiscoveryEvidence.created_at, DiscoveryEvidence.id)).all()
    return candidate_view(row[0], row[1], list(evidence))


def list_runs(s: Session, limit: int, offset: int) -> tuple[list[dict], int]:
    runs = s.scalars(select(AgentRun).order_by(AgentRun.started_at.desc(), AgentRun.id).limit(limit)
                     .offset(offset)).all()
    return [run_view(r) for r in runs], s.scalar(select(func.count()).select_from(AgentRun)) or 0


def get_run(s: Session, run_id: uuid.UUID) -> dict | None:
    run = s.get(AgentRun, run_id)
    if run is None:
        return None
    steps = s.scalars(select(AgentToolCall).where(AgentToolCall.agent_run_id == run_id)
                      .order_by(AgentToolCall.sequence)).all()
    out = run_view(run, list(steps))
    out["candidate_ids"] = [str(i) for i in s.scalars(select(DiscoveryCandidate.id)
                                                      .where(DiscoveryCandidate.agent_run_id == run_id)).all()]
    return out
