"""Admin read models for research tasks, source health and brand identity (Phase 15C).

Shown: task parameters (public names / ids only), outcomes, bounded tool traces (tool, domain, status, counts),
agent run counters and termination reasons. Never shown: page text, model rationale / reasoning, creator data,
secrets. Demand appears only as k-anonymous category counts."""

from __future__ import annotations

import uuid

from sqlalchemy import text
from sqlalchemy.orm import Session

_TASK_COLS = """t.id, t.kind, t.status, t.origin, t.priority, t.dedup_key, t.brand_id, b.name AS brand_name, t.event_id,
                t.params, t.attempts, t.next_attempt_at, t.result->>'summary' AS summary, t.error, t.requested_by,
                t.created_at, t.started_at, t.finished_at, t.agent_run_id"""


def _task(r) -> dict:
    d = dict(r._mapping)
    for k in ("id", "brand_id", "event_id", "agent_run_id"):
        d[k] = str(d[k]) if d[k] else None
    return d


def summary(s: Session) -> dict:
    by = s.execute(text("SELECT kind, status, count(*) FROM research_tasks GROUP BY kind, status")).all()
    matrix: dict = {}
    for kind, st, n in by:
        matrix.setdefault(kind, {})[st] = n
    last_plan = s.execute(text("SELECT value FROM pipeline_state WHERE key = 'research_last_plan'")).scalar()
    recent = s.execute(text("""
        SELECT count(*) FILTER (WHERE status = 'succeeded') AS succeeded,
               count(*) FILTER (WHERE status = 'no_finding') AS no_finding,
               count(*) FILTER (WHERE status = 'failed') AS failed,
               count(*) FILTER (WHERE status = 'skipped') AS skipped,
               COALESCE(sum((result->>'ingested')::int), 0) AS articles_ingested
        FROM research_tasks WHERE finished_at > now() - interval '7 days'""")).one()
    from app.research.planner import category_demand

    return {"by_kind_status": matrix, "last_plan": last_plan, "last_7_days": dict(recent._mapping),
            "demand": category_demand(s, 3),
            "note": "Demand = creators per category (categories with fewer than 3 creators are hidden)."}


def list_tasks(s: Session, *, status: str | None, kind: str | None, limit: int, offset: int) -> tuple[list, int]:
    where, p = ["TRUE"], {"limit": limit, "offset": offset}
    if status:
        where.append("t.status = :status")
        p["status"] = status
    if kind:
        where.append("t.kind = :kind")
        p["kind"] = kind
    w = " AND ".join(where)
    total = s.execute(text(f"SELECT count(*) FROM research_tasks t WHERE {w}"), p).scalar_one()
    rows = s.execute(text(f"""SELECT {_TASK_COLS} FROM research_tasks t LEFT JOIN brands b ON b.id = t.brand_id
                              WHERE {w} ORDER BY t.created_at DESC, t.id LIMIT :limit OFFSET :offset"""), p).all()
    return [_task(r) for r in rows], total


def task_detail(s: Session, task_id: uuid.UUID) -> dict | None:
    r = s.execute(text(f"""SELECT {_TASK_COLS}, t.result FROM research_tasks t LEFT JOIN brands b ON b.id = t.brand_id
                           WHERE t.id = :id"""), {"id": task_id}).first()
    if r is None:
        return None
    out = _task(r)
    result = dict(out.pop("result") or {})
    ids = [i for i in result.pop("article_ids", []) if isinstance(i, str)][:20]
    out["result"] = result
    out["articles"] = [dict(a._mapping) | {"id": str(a.id)} for a in s.execute(text("""
        SELECT a.id, a.title, a.url, a.published_at, a.processing_status,
               (SELECT count(*) FROM article_brands ab WHERE ab.article_id = a.id) AS linked_brands
        FROM articles a WHERE a.id = ANY(CAST(:ids AS uuid[]))"""), {"ids": ids})] if ids else []
    if r.agent_run_id:
        run = s.execute(text("""SELECT status, termination_reason, tool_call_count, model_call_count,
                                       invalid_output_count, input_tokens, output_tokens, started_at, finished_at
                                FROM agent_runs WHERE id = :id"""), {"id": r.agent_run_id}).first()
        steps = s.execute(text("""SELECT sequence, step_type, tool_name, status FROM agent_tool_calls
                                  WHERE agent_run_id = :id ORDER BY sequence"""), {"id": r.agent_run_id}).all()
        out["agent_run"] = (dict(run._mapping) if run else None)
        out["agent_steps"] = [dict(x._mapping) for x in steps]  # tool usage only: no arguments or rationale
    return out


def source_health(s: Session) -> list[dict]:
    rows = s.execute(text("""
        SELECT src.id, src.name, src.source_type, src.origin, src.is_active, src.source_url, src.crawl_config,
               st.last_error, st.last_http_status, st.consecutive_failures, st.last_attempted_at,
               st.last_successful_at, st.rate_limited_until,
               (SELECT cr.status FROM crawl_runs cr WHERE cr.source_id = src.id ORDER BY cr.started_at DESC LIMIT 1)
                   AS last_status,
               (SELECT count(*) FROM articles a WHERE a.source_id = src.id) AS articles,
               (SELECT count(*) FROM articles a WHERE a.source_id = src.id AND a.fetched_at > now() - interval '7 days')
                   AS articles_7d,
               (SELECT count(*) FROM article_contents c JOIN articles a ON a.id = c.article_id
                WHERE a.source_id = src.id AND c.status = 'fetched') AS full_text,
               (SELECT count(*) FROM article_contents c JOIN articles a ON a.id = c.article_id
                WHERE a.source_id = src.id AND c.status IN ('blocked', 'unavailable', 'failed')) AS full_text_unavailable
        FROM sources src LEFT JOIN source_crawl_state st ON st.source_id = src.id
        ORDER BY src.is_active DESC, src.origin, src.name
    """)).all()
    out = []
    for r in rows:
        d = dict(r._mapping)
        d["id"] = str(d["id"])
        cfg = d.pop("crawl_config") or {}
        d["proposed_ingestion"] = cfg.get("proposed_ingestion")
        d["fetch_full_text"] = cfg.get("fetch_full_text", True)
        out.append(d)
    return out


def duplicates(s: Session) -> list[dict]:
    from app.identity import find_conflicts

    return [{"brand_a": str(c.brand_a), "brand_b": str(c.brand_b), "names": list(c.names), "basis": list(c.basis),
             "auto_mergeable": c.auto_mergeable, "domain": c.domain} for c in find_conflicts(s, limit=100)]


def merges(s: Session, limit: int = 50) -> list[dict]:
    rows = s.execute(text("""
        SELECT m.id, m.method, m.actor, m.evidence, m.created_at, sb.name AS source_name, tb.name AS target_name,
               m.source_brand_id, m.target_brand_id
        FROM brand_merges m JOIN brands sb ON sb.id = m.source_brand_id JOIN brands tb ON tb.id = m.target_brand_id
        ORDER BY m.created_at DESC LIMIT :n"""), {"n": limit}).all()
    return [dict(r._mapping) | {"id": str(r.id), "source_brand_id": str(r.source_brand_id),
                                "target_brand_id": str(r.target_brand_id)} for r in rows]


def pipeline_health(s: Session) -> dict:
    """Phase 15D: provider states (as the workers last reported them), creator match request queue and latency,
    and research scheduling fairness. Aggregates only: no creator identities."""
    from app.providers import provider_states
    from app.research.scheduling import GROUPS, STATE_KEY

    req = s.execute(text("""
        SELECT count(*) FILTER (WHERE status = 'pending') AS pending,
               count(*) FILTER (WHERE status = 'running') AS running,
               count(*) FILTER (WHERE status = 'done' AND finished_at > now() - interval '24 hours') AS done_24h,
               count(*) FILTER (WHERE status = 'failed' AND finished_at > now() - interval '24 hours') AS failed_24h,
               percentile_cont(0.5) WITHIN GROUP (ORDER BY extract(epoch FROM finished_at - requested_at))
                   FILTER (WHERE status = 'done' AND finished_at > now() - interval '24 hours') AS p50_s,
               percentile_cont(0.9) WITHIN GROUP (ORDER BY extract(epoch FROM finished_at - requested_at))
                   FILTER (WHERE status = 'done' AND finished_at > now() - interval '24 hours') AS p90_s
        FROM creator_match_requests""")).mappings().one()
    queued = s.execute(text("""
        SELECT kind, count(*) AS n, extract(epoch FROM now() - min(created_at)) AS oldest_s
        FROM research_tasks WHERE status = 'queued' GROUP BY kind""")).all()
    finished = s.execute(text("""
        SELECT kind, count(*) FROM research_tasks WHERE finished_at > now() - interval '24 hours'
        GROUP BY kind""")).all()
    groups: dict = {}
    for kind, n, oldest in queued:
        g = groups.setdefault(GROUPS.get(kind, "enrichment"), {"queued": 0, "oldest_queued_hours": 0.0,
                                                              "finished_24h": 0})
        g["queued"] += n
        g["oldest_queued_hours"] = max(g["oldest_queued_hours"], round(float(oldest) / 3600, 1))
    for kind, n in finished:
        groups.setdefault(GROUPS.get(kind, "enrichment"), {"queued": 0, "oldest_queued_hours": 0.0,
                                                          "finished_24h": 0})["finished_24h"] += n
    fair = s.execute(text("SELECT value FROM pipeline_state WHERE key = :k"), {"k": STATE_KEY}).scalar() or {}
    return {
        "providers": provider_states(s),
        "matching_requests": {k: (round(float(v), 1) if isinstance(v, float) else v) for k, v in req.items()},
        "research_groups": groups, "research_served_total": fair.get("served", {}),
        "llm_usage_today": _llm_usage(s),
    }


def _llm_usage(s: Session) -> dict:
    """Phase 15E: hosted-LLM metering for the current quota day (counts, tokens, latency; no content)."""
    from app.agents.llm.factory import get_gemini_settings
    from app.agents.llm.usage import quota_day, usage_today

    st = get_gemini_settings()
    return {"day": quota_day().isoformat(), "rows": usage_today(s),
            "limits": {"daily_requests": st.gemini_daily_request_limit, "daily_tokens": st.gemini_daily_token_limit,
                       "per_purpose_requests": st.limits.purpose_requests}}
