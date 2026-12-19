"""Phase 15E: task-specific success criteria for agent findings, and routing of verified findings into the
automatic Phase 15 pipeline.

A finding is *useful* only when it adds information the pipeline does not already have:
  * corroboration (event investigation): at least one cited stored article or fetched page that is independent of
    the event's existing evidence (not one of its articles, and from a different source and web domain). Re-citing
    the event's own source is not a finding.
  * discovery (niche / global brand discovery): an unregistered brand, or a cited article/page that is not yet
    linked to the cited registered brand.
Useless submissions are refused (the agent may continue looking or finish); they are counted, not stored.

A useful finding is ROUTED, not accepted: for every cited article in the store, the brand name is located verbatim
in the article's own text and recorded as a mention (`article_entities`, extraction_method 'agent_evidence',
resolution 'unresolved'). From there the existing automatic policies decide, exactly as for NER mentions:
registered names are linked by `processing.linking.relink`, unregistered names go through the 15A brand-discovery
policy, linked pairs are classified by the signal rules / capped LLM and evaluated by the eligibility policy.
Nothing is accepted by the agent: a weak signal stays weak, an unsupported name is never registered. The candidate
row is kept for audit with status 'routed'."""

from __future__ import annotations

import re
import uuid
from dataclasses import dataclass
from datetime import timedelta

import httpx
from sqlalchemy import text

from app.normalization import normalize_name


@dataclass(frozen=True)
class TaskSpec:
    kind: str  # corroboration | discovery
    event_id: uuid.UUID | None = None
    brand_id: uuid.UUID | None = None
    window_days: int = 45  # corroborating evidence must be published this close to the event's own coverage

    @property
    def excluded_tools(self) -> frozenset[str]:
        """Tools a research task cannot use profitably (RSS is the crawler's job; corroboration needs no demand).
        Hiding them shortens every prompt; calls to them are refused as unknown tools."""
        base = {"fetch_rss", "get_recent_source_articles"}
        return frozenset(base | {"get_creator_demand"} if self.kind == "corroboration" else base)

    def requirement(self) -> str:
        if self.kind == "corroboration":
            return (f"SUCCESS REQUIRES INDEPENDENT EVIDENCE: cite at least one article or page that is NOT already part "
                    "of the event and comes from a DIFFERENT publisher than the event's existing sources (listed by "
                    f"search_events), published within {self.window_days} days of the event's coverage and about the same "
                    "announcement. Re-citing the event's own source, or older/unrelated coverage, is refused. Stored articles rarely contain "
                    "independent coverage: use search_web, then fetch_webpage, unless search_articles already shows "
                    "a different publisher. If none is found, finish with no_finding.")
        return ("SUCCESS REQUIRES NEW INFORMATION: a brand not yet registered, or an article/page not yet linked to the "
                "brand you cite. Articles already linked to that brand (search_articles shows linked_brands) are "
                "refused as already known. search_web and fetch_webpage can find coverage not yet in the store.")


def spec_for(task, window_days: int = 45) -> TaskSpec | None:
    if task.kind == "event_investigation":
        return TaskSpec("corroboration", event_id=task.event_id, brand_id=task.brand_id, window_days=window_days)
    if task.kind in ("niche_discovery", "brand_discovery"):
        return TaskSpec("discovery")
    return None


def _domain(url: str) -> str:
    try:
        host = httpx.URL(url).host.lower()
    except Exception:  # noqa: BLE001
        return ""
    return host[4:] if host.startswith("www.") else host


def _cited(checked) -> list:
    return [r for r, _, _ in checked.citations if r.kind in ("stored_article", "webpage")]


def _article_id(s, record) -> uuid.UUID | None:
    return record.article_id or s.scalar(text("SELECT id FROM articles WHERE normalized_url = :u"),
                                         {"u": record.normalized_url})


def assess(s, spec: TaskSpec | None, checked) -> tuple[bool, str]:
    """(useful, reason). Without a task spec (manual discovery-agent runs) every validated finding counts."""
    if spec is None:
        return True, "no task requirement"
    records = _cited(checked)
    if spec.kind == "corroboration":
        if spec.brand_id and checked.brand_id and checked.brand_id != spec.brand_id:
            return False, "the finding is about a different brand than the event under investigation"
        rows = s.execute(text("""
            SELECT a.id, a.normalized_url, a.url, a.source_id, a.published_at FROM event_articles ea JOIN articles a ON a.id = ea.article_id
            WHERE ea.event_id = :e"""), {"e": spec.event_id}).all() if spec.event_id else []
        ids = {r.id for r in rows}
        urls = {r.normalized_url for r in rows}
        sources = {r.source_id for r in rows if r.source_id}
        domains = {_domain(r.url) for r in rows} - {""}
        dates = [r.published_at for r in rows if r.published_at]
        window = timedelta(days=spec.window_days)
        stale = False
        for rec in records:
            aid = _article_id(s, rec)
            source = rec.source_id or (s.scalar(text("SELECT source_id FROM articles WHERE id = :a"), {"a": aid})
                                       if aid else None)
            if aid in ids or rec.normalized_url in urls:
                continue
            if (source and source in sources) or _domain(rec.url) in domains:
                continue
            published = rec.published_at or (s.scalar(text("SELECT published_at FROM articles WHERE id = :a"),
                                                      {"a": aid}) if aid else None)
            if dates and (published is None or published < min(dates) - window or published > max(dates) + window):
                stale = True  # undated, or too far from the event's coverage to corroborate the same announcement
                continue
            return True, f"independent evidence from {_domain(rec.url) or 'a different source'}"
        if stale:
            return False, (f"no independent evidence: the other-publisher item is undated or more than "
                           f"{spec.window_days} days from the event's coverage")
        return False, ("no independent evidence: every cited item is the event's own article or from the same "
                       "publisher")
    if checked.brand_id is None:
        return True, "brand not registered yet"
    for rec in records:
        aid = _article_id(s, rec)
        if aid is None:
            return True, "coverage not yet in the store"
        linked = s.scalar(text("SELECT 1 FROM article_brands WHERE article_id = :a AND brand_id = :b"),
                          {"a": aid, "b": checked.brand_id})
        if not linked:
            return True, "article not yet linked to the brand"
    return False, "already known: every cited article is already linked to this brand"


def brand_names(s, checked) -> list[str]:
    if checked.brand_id is None:
        return [checked.proposed_name] if checked.proposed_name else []
    rows = s.execute(text("""SELECT name FROM brands WHERE id = :b
                             UNION SELECT alias FROM brand_aliases WHERE brand_id = :b"""), {"b": checked.brand_id})
    return sorted({r[0] for r in rows if r[0]}, key=len, reverse=True)


def locate(names: list[str], fields: list[tuple[str, str | None]]) -> tuple[str, int, int, str] | None:
    """First verbatim occurrence of a brand name (word-bounded; exact case first) as (field, start, end, text)."""
    for flags in (0, re.IGNORECASE):
        for field, body in fields:
            if not body:
                continue
            for name in names:
                m = re.search(rf"(?<![\w]){re.escape(name)}(?![\w])", body, flags)
                if m:
                    return field, m.start(), m.end(), m.group(0)
    return None


def route(s, checked) -> dict:
    """Record the cited brand mention in each stored cited article. Idempotent; returns counts for the audit note."""
    names = brand_names(s, checked)
    out = {"mentions_added": 0, "articles": 0, "not_located": 0, "not_stored": 0}
    for rec in _cited(checked):
        aid = _article_id(s, rec)
        if aid is None:
            out["not_stored"] += 1  # a fetched page; routed after the research task ingests it
            continue
        out["articles"] += 1
        art = s.execute(text("""SELECT a.title, a.summary, c.text AS content FROM articles a
                                LEFT JOIN article_contents c ON c.article_id = a.id WHERE a.id = :a"""),
                        {"a": aid}).first()
        hit = locate(names, [("title", art.title), ("summary", art.summary), ("content", art.content)])
        if hit is None:
            out["not_located"] += 1
            continue
        field, start, end, found = hit
        normalized = normalize_name(found)
        if not normalized:
            out["not_located"] += 1
            continue
        added = s.execute(text("""
            INSERT INTO article_entities (id, article_id, name, normalized_name, entity_type, spacy_label, source_field,
                                          start_offset, end_offset, extraction_method, resolution)
            VALUES (:id, :a, :n, :nn, 'organization', NULL, :f, :s, :e, 'agent_evidence', 'unresolved')
            ON CONFLICT DO NOTHING RETURNING id"""),
            {"id": uuid.uuid4(), "a": aid, "n": found[:200], "nn": normalized, "f": field, "s": start, "e": end}
        ).scalar()
        out["mentions_added"] += 1 if added else 0
    return out


def route_pending(session_factory, run_id: uuid.UUID) -> int:
    """After a research task ingested the run's fetched pages: route the run's routed candidates again so the
    newly stored articles get their mention too. Returns mentions added."""
    from app.agents.validation import checked_from_candidate

    added = 0
    with session_factory() as s, s.begin():
        ids = s.scalars(text("SELECT id FROM discovery_candidates WHERE agent_run_id = :r AND status = 'routed'"),
                        {"r": run_id}).all()
        for cid in ids:
            added += route(s, checked_from_candidate(s, cid))["mentions_added"]
    return added


CORROBORATION_WAIT = timedelta(hours=48)  # long enough for processing, embeddings and event grouping to catch up


def confirm_corroborations(session_factory, now, *, limit: int = 50) -> dict[str, int]:
    """Settle routed corroboration findings with the existing event grouping and deduplication (no LLM, no fetch).

    corroborated:     a cited article joined the investigated event and is a different story (Phase 6 duplicate
                      links / content hash, as eligibility counts stories) from a different publisher than every
                      other member, so the eligibility policy sees genuinely independent evidence.
    not_corroborated: the cited coverage was grouped into another event, is a copy of the event's existing story,
                      was never stored, or was not grouped within CORROBORATION_WAIT.
    The research task becomes 'succeeded' only when corroborated."""
    from app.matching.facts import _story_keys

    out = {"corroborated": 0, "not_corroborated": 0}
    with session_factory() as s:
        rows = s.execute(text("""
            SELECT c.id, c.event_id, c.brand_id, c.created_at, rt.id AS task_id
            FROM discovery_candidates c JOIN research_tasks rt ON rt.agent_run_id = c.agent_run_id
            WHERE c.status = 'routed' AND rt.kind = 'event_investigation' AND c.event_id IS NOT NULL
              AND rt.status NOT IN ('queued', 'running')
            ORDER BY c.created_at LIMIT :n"""), {"n": limit}).all()
    for row in rows:
        with session_factory() as s, s.begin():
            cited = s.execute(text("""
                SELECT DISTINCT a.id, a.source_id FROM discovery_evidence e JOIN articles a ON a.normalized_url = e.normalized_url
                WHERE e.candidate_id = :c"""), {"c": row.id}).all()
            members = s.execute(text("SELECT ea.article_id, a.source_id FROM event_articles ea "
                                     "JOIN articles a ON a.id = ea.article_id WHERE ea.event_id = :e"),
                                {"e": row.event_id}).all()
            member_ids = {m.article_id for m in members}
            keys = _story_keys(s, list(member_ids | {c.id for c in cited}))
            verdict, why = None, None
            for c in cited:
                if c.id not in member_ids:
                    continue
                others = [m for m in members if m.article_id != c.id]
                if not others:
                    continue
                if all(keys[m.article_id] != keys[c.id] for m in others) and \
                        all(m.source_id is None or m.source_id != c.source_id for m in others):
                    verdict, why = "corroborated", "joined the event as an independent story"
                    break
                why = "joined the event, but as a copy of an existing story or from the same publisher"
            if verdict is None:
                elsewhere = s.scalar(text("""
                    SELECT 1 FROM event_articles ea WHERE ea.article_id = ANY(CAST(:ids AS uuid[]))
                      AND ea.brand_id = :b AND ea.event_id <> :e LIMIT 1"""),
                    {"ids": [str(c.id) for c in cited], "b": row.brand_id, "e": row.event_id})
                if elsewhere:
                    verdict, why = "not_corroborated", "event grouping placed the coverage in a different event"
                elif not cited:
                    verdict, why = "not_corroborated", "the cited page was not stored (undated or outside the window)"
                elif why or now - row.created_at > CORROBORATION_WAIT:
                    verdict = "not_corroborated"
                    why = why or "not grouped into the event within 48 hours"
            if verdict is None:
                continue  # still waiting for processing / grouping
            s.execute(text("""UPDATE discovery_candidates SET status = :st, updated_at = now(),
                              validation_notes = left(concat_ws('; ', validation_notes, CAST(:n AS text)), 2000)
                              WHERE id = :c AND status = 'routed'"""),
                      {"st": verdict, "n": f"{verdict}: {why}", "c": row.id})
            s.execute(text("""UPDATE research_tasks SET
                                  status = CASE WHEN :ok THEN 'succeeded' ELSE status END,
                                  result = jsonb_set(COALESCE(result, '{}'::jsonb), '{agent,corroboration}',
                                                     to_jsonb(CAST(:v AS text)), true)
                              WHERE id = :t AND jsonb_typeof(result->'agent') = 'object'"""),
                      {"ok": verdict == "corroborated", "v": verdict, "t": row.task_id})
            out[verdict] += 1
    return out
