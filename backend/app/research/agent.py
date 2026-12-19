"""Optional local-LLM research (RESEARCH_AGENT_PROVIDER=ollama): runs the existing bounded DiscoveryAgent with a
task brief, then ingests ONLY webpages the agent actually fetched (ledger 'W' records: SSRF-safe fetch, robots)
that pass the same checks as the deterministic workflow (publication date in window, brand named). The model's
claims, ids and rationale are never stored as facts; its optional submission stays a pending discovery
candidate (existing review flow)."""

from __future__ import annotations

from datetime import timedelta

from app.research import workflows


def brief_for(task) -> str | None:
    p = task.params or {}
    if task.kind == "niche_discovery":
        return f"find recent public news of brands running creator/influencer marketing for {p.get('label')} creators"
    if task.kind == "event_investigation":
        return f"find independent recent coverage of {p.get('brand_name')}'s {p.get('signal_type') or 'activity'}"
    if task.kind == "brand_discovery":
        return f"find recent public news matching: {p.get('query')}"
    return None


def run_agent_task(build_agent, ctx: workflows.Context, task) -> dict:
    """build_agent(brief) -> DiscoveryAgent. Returns stats like search_and_ingest plus the agent run id."""
    from app.crawler.pages import ArticlePage
    from app.research.ingest import ingest_page

    brief = brief_for(task)
    if brief is None:
        return {"agent": "not_applicable"}
    from app.agents.routing import route_pending, spec_for

    agent = build_agent(brief)
    agent.task_spec = spec_for(task, ctx.settings.research_max_page_age_days)  # Phase 15E: task-specific success criteria + routing to the pipeline
    report = agent.run()
    stats = {"agent_run_id": str(report.run_id), "agent_status": report.status,
             "agent_termination": report.termination_reason, "agent_error": (getattr(agent, "_error", None) or "")[:120]
             or None, "ingested": 0, "rejected": {}, "article_ids": [],
             "webpages_fetched": sum(1 for r in agent.ledger.evidence.values() if r.kind == "webpage")}
    name = (task.params or {}).get("brand_name") if task.kind == "event_investigation" else None
    for rec in agent.ledger.evidence.values():
        if rec.kind != "webpage":
            continue
        why = None
        if rec.published_at is None:
            why = "no_publication_date"
        elif ctx.now - rec.published_at > timedelta(days=ctx.settings.research_max_page_age_days):
            why = "outside_evidence_window"
        title, _, rest = rec.text.partition("\n")
        description, _, body = rest.partition("\n")
        page = ArticlePage(title=title[:500], description=description[:2000], published_at=rec.published_at,
                           text=body[:20000] or None, extractor="paragraphs" if body else "meta", accessible=True,
                           json_ld_type=None)
        if why is None and name and not workflows._mentions(page, name):
            why = "brand_not_mentioned"
        if why:
            stats["rejected"][why] = stats["rejected"].get(why, 0) + 1
            continue
        with ctx.sessions() as s, s.begin():
            article_id, created = ingest_page(s, rec.url, page, ctx.now)
        if created:
            stats["ingested"] += 1
            stats["article_ids"].append(str(article_id))
    # Phase 15E: submissions are counted apart from useful findings (routed to the automatic pipeline)
    from sqlalchemy import text

    with ctx.sessions() as s:
        stats["submissions"] = s.scalar(text(
            "SELECT count(*) FROM agent_tool_calls WHERE agent_run_id = :r AND tool_name = 'submit_discovery_candidate'"),
            {"r": report.run_id}) or 0
        stats["useful_findings"] = s.scalar(text(
            "SELECT count(*) FROM discovery_candidates WHERE agent_run_id = :r AND status = 'routed'"),
            {"r": report.run_id}) or 0
    if stats["useful_findings"] and stats["article_ids"]:
        stats["mentions_routed_after_ingest"] = route_pending(ctx.sessions, report.run_id)
    return stats
