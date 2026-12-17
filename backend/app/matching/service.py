"""Matching pipeline: per run, (0) refresh creator/event embeddings of the active version, (1) score every
accepted event's creator-independent intent once (persisted per scoring version), then per creator
(2) retrieve a bounded candidate set and (3) score, rank and upsert leads in one short transaction.

Stage 1, retrieval (union, capped at RetrievalConfig.candidate_limit, deterministic order):
  taxonomy  events whose brand industry is mapped from one of the creator's categories (weight >= min)
  niche     events whose brand has a curated niche equal to / in the subtree of / above a creator niche
  semantic  nearest events (creator vs event embedding) and events of the nearest brands (creator vs brand
            embedding), pgvector cosine in the active embedding version only
  existing  events of the creator's existing leads (always re-scored, so they can expire or be withdrawn)
Exhaustive mode scores every event-eligible event (evaluation only).

Lead state rules: creator states (saved, dismissed), relevance feedback and last_notified_at are never changed
by matching. The system moves active -> expired (deadline passed / no longer actionable) or active -> withdrawn
(otherwise ineligible), and expired/withdrawn -> active when eligible again. Dismissed leads are never
reactivated. A lead is created only for an eligible opportunity.
"""

from __future__ import annotations

import json
import logging
import time
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime

from sqlalchemy import text
from sqlalchemy.orm import Session, sessionmaker

from app.crawler.logfmt import kv
from app.embeddings.versions import EmbeddingVersionInfo, get_active
from app.matching import embeddings as emb
from app.matching.config import DEFAULT_CONFIG, ScoringConfig
from app.matching.facts import load_creator_facts, load_event_facts, load_taxonomy, select_creators
from app.matching.scoring import (
    CreatorFacts,
    EventFacts,
    Evaluation,
    IntentResult,
    Similarities,
    Taxonomy,
    evaluate,
    event_eligibility,
    freshness_score,
    intent_score,
)
from app.models import Lead, MatchingRun

logger = logging.getLogger("app.matching")

MATCHING_LOCK_KEY = 0x5349_4d41_0004  # one matching run at a time (any process)


@dataclass
class RunReport:
    run_id: uuid.UUID | None = None
    status: str = "completed"
    eligible_events: int = 0
    creators_selected: int = 0
    creators_processed: int = 0
    candidates_retrieved: int = 0
    leads_created: int = 0
    leads_updated: int = 0
    excluded_ineligible: int = 0
    leads_expired: int = 0
    leads_withdrawn: int = 0
    embeddings_generated: int = 0
    failures: int = 0
    errors: list[str] = field(default_factory=list)
    duration_ms: int = 0
    evaluations: dict = field(default_factory=dict)  # creator_id -> ranked list[Evaluation] (eligible only)

    def counts(self) -> dict:
        return {k: getattr(self, k) for k in (
            "eligible_events", "creators_selected", "creators_processed", "candidates_retrieved", "leads_created",
            "leads_updated", "excluded_ineligible", "leads_expired", "leads_withdrawn", "embeddings_generated",
            "failures")}


@dataclass
class EventContext:
    facts: dict[uuid.UUID, EventFacts]
    intents: dict[uuid.UUID, IntentResult]
    eligible: list[uuid.UUID]           # creator-independent eligibility passed (sorted)
    taxonomy: Taxonomy


def _sanitize(exc: Exception) -> str:
    return f"{type(exc).__name__}"[:200]


class MatchingService:
    def __init__(self, sessions: sessionmaker[Session], embedder=None, cfg: ScoringConfig = DEFAULT_CONFIG) -> None:
        self.sessions = sessions
        self.embedder = embedder
        self.cfg = cfg

    # ----------------------------------------------------------------------------------- events
    def event_context(self, now: datetime, event_ids: list[uuid.UUID] | None = None) -> EventContext:
        with self.sessions() as s:
            facts = load_event_facts(s, event_ids, accepted_only=True)
            taxonomy = load_taxonomy(s)
        intents = {eid: intent_score(f, self.cfg) for eid, f in facts.items()}
        eligible = sorted((eid for eid, f in facts.items()
                           if not event_eligibility(f, intents[eid], freshness_score(f, now, self.cfg), self.cfg)), key=str)
        return EventContext(facts, intents, eligible, taxonomy)

    def persist_intents(self, ctx: EventContext, now: datetime) -> None:
        if not ctx.intents:
            return
        with self.sessions() as s, s.begin():
            for eid, intent in ctx.intents.items():
                s.execute(text("""
                    INSERT INTO event_intent_scores (event_id, scoring_version, intent_score, breakdown, computed_at)
                    VALUES (:e, :v, :i, CAST(:b AS jsonb), :t)
                    ON CONFLICT (event_id, scoring_version) DO UPDATE
                    SET intent_score = EXCLUDED.intent_score, breakdown = EXCLUDED.breakdown, computed_at = EXCLUDED.computed_at
                """), {"e": eid, "v": self.cfg.version, "i": intent.score, "t": now,
                       "b": json.dumps(intent.as_dict())})

    # -------------------------------------------------------------------------------- retrieval
    def similarities(self, s: Session, creator_id: uuid.UUID, version: EmbeddingVersionInfo | None,
                     ctx: EventContext, event_ids: list[uuid.UUID]) -> dict[uuid.UUID, Similarities]:
        if version is None or not event_ids:
            return {}
        ids = [str(e) for e in event_ids]
        event_sims = dict(s.execute(text(f"""
            SELECT ee.event_id, 1 - (ee.embedding <=> ce.embedding)
            FROM creator_embeddings ce JOIN event_embeddings ee ON ee.embedding_version_id = ce.embedding_version_id
            WHERE ce.creator_profile_id = :c AND ce.embedding_version_id = {int(version.id)}
              AND ee.event_id = ANY(CAST(:ids AS uuid[]))"""), {"c": creator_id, "ids": ids}).all())
        brands = list({str(ctx.facts[e].brand_id) for e in event_ids})
        brand_sims = dict(s.execute(text(f"""
            SELECT be.brand_id, 1 - (be.embedding <=> ce.embedding)
            FROM creator_embeddings ce JOIN brand_embeddings be ON be.embedding_version_id = ce.embedding_version_id
            WHERE ce.creator_profile_id = :c AND ce.embedding_version_id = {int(version.id)}
              AND be.brand_id = ANY(CAST(:b AS uuid[]))"""), {"c": creator_id, "b": brands}).all())
        return {e: Similarities(event_sims.get(e), brand_sims.get(ctx.facts[e].brand_id)) for e in event_ids}

    def retrieve(self, s: Session, creator: CreatorFacts, version: EmbeddingVersionInfo | None, ctx: EventContext,
                 existing: list[uuid.UUID]) -> tuple[list[uuid.UUID], dict[uuid.UUID, list[str]]]:
        r = self.cfg.retrieval
        eligible = set(ctx.eligible)
        sources: dict[uuid.UUID, list[str]] = {}

        def add(eid, source):
            if eid in eligible:
                sources.setdefault(eid, [])
                if source not in sources[eid]:
                    sources[eid].append(source)

        mapped = {ind for cat in creator.categories
                  for ind, w in self.cfg.category_industry_map.get(cat, {}).items() if w >= r.taxonomy_min_weight}
        related_niches = set(creator.niche_ids)
        for nid, anc in ctx.taxonomy.ancestors.items():
            if nid in creator.niche_ids:
                related_niches |= anc
            if anc & creator.niche_ids:
                related_niches.add(nid)
        for eid in ctx.eligible:
            f = ctx.facts[eid]
            if mapped & set(f.brand_industries):
                add(eid, "taxonomy")
            if related_niches & f.brand_niche_ids:
                add(eid, "niche")
        semantic_rank: dict[uuid.UUID, int] = {}
        if version is not None and ctx.eligible:
            ids = [str(e) for e in ctx.eligible]
            rows = s.execute(text(f"""
                SELECT ee.event_id FROM creator_embeddings ce
                JOIN event_embeddings ee ON ee.embedding_version_id = ce.embedding_version_id
                WHERE ce.creator_profile_id = :c AND ce.embedding_version_id = {int(version.id)}
                  AND ee.event_id = ANY(CAST(:ids AS uuid[]))
                ORDER BY ee.embedding <=> ce.embedding, ee.event_id LIMIT :k"""),
                {"c": creator.creator_id, "ids": ids, "k": r.semantic_event_pool}).scalars().all()
            for rank, eid in enumerate(rows):
                add(eid, "semantic_event")
                semantic_rank.setdefault(eid, rank)
            brand_ids = list({str(ctx.facts[e].brand_id) for e in ctx.eligible})
            near_brands = s.execute(text(f"""
                SELECT be.brand_id FROM creator_embeddings ce
                JOIN brand_embeddings be ON be.embedding_version_id = ce.embedding_version_id
                WHERE ce.creator_profile_id = :c AND ce.embedding_version_id = {int(version.id)}
                  AND be.brand_id = ANY(CAST(:b AS uuid[]))
                ORDER BY be.embedding <=> ce.embedding, be.brand_id LIMIT :k"""),
                {"c": creator.creator_id, "b": brand_ids, "k": r.semantic_brand_pool}).scalars().all()
            brand_rank = {b: i for i, b in enumerate(near_brands)}
            for eid in ctx.eligible:
                if ctx.facts[eid].brand_id in brand_rank:
                    add(eid, "semantic_brand")
                    semantic_rank.setdefault(eid, len(rows) + brand_rank[ctx.facts[eid].brand_id])
        ordered = sorted(sources, key=lambda e: (-len(sources[e]), semantic_rank.get(e, 10**6),
                                                 -ctx.facts[e].first_seen_at.timestamp(), str(e)))
        chosen = ordered[:r.candidate_limit]
        for eid in existing:  # always re-score the creator's existing leads
            if eid not in chosen:
                chosen.append(eid)
                sources.setdefault(eid, []).append("existing_lead")
        return chosen, sources

    # ---------------------------------------------------------------------------------- scoring
    def score_creator(self, s: Session, creator: CreatorFacts, version, ctx: EventContext, now: datetime,
                      existing: list[uuid.UUID], exhaustive: bool = False) -> tuple[list[Evaluation], dict]:
        if exhaustive:
            candidates = sorted(set(ctx.eligible) | set(existing), key=str)
            sources = {e: ["exhaustive"] for e in candidates}
        else:
            candidates, sources = self.retrieve(s, creator, version, ctx, existing)
        missing = [e for e in candidates if e not in ctx.facts]
        if missing:  # existing leads whose event is no longer accepted: load to score them as ineligible
            extra = load_event_facts(s, missing, accepted_only=False)
            ctx.facts.update(extra)
            for eid, f in extra.items():
                ctx.intents[eid] = intent_score(f, self.cfg)
        candidates = [e for e in candidates if e in ctx.facts]
        sims = self.similarities(s, creator.creator_id, version, ctx, candidates)
        evaluations = [evaluate(creator, ctx.facts[e], sims.get(e, Similarities()), ctx.taxonomy, now, self.cfg,
                                ctx.intents[e]) for e in candidates]
        for ev in evaluations:
            ev.breakdown["retrieval"] = {"sources": sources.get(ev.event_id, [])}
        evaluations.sort(key=Evaluation.sort_key)
        return evaluations, sources

    def upsert_leads(self, s: Session, creator_id: uuid.UUID, evaluations: list[Evaluation], now: datetime,
                     report: RunReport) -> None:
        existing = {lead.event_id: lead for lead in s.query(Lead).filter(Lead.creator_id == creator_id)
                    .with_for_update().all()}
        for ev in evaluations:
            lead = existing.get(ev.event_id)
            if lead is None:
                if not ev.eligible:
                    report.excluded_ineligible += 1
                    continue
                s.add(Lead(creator_id=creator_id, brand_id=ev.brand_id, event_id=ev.event_id, status="active",
                           first_matched_at=now, last_scored_at=now, status_changed_at=now, **self._scores(ev)))
                report.leads_created += 1
                continue
            for k, v in self._scores(ev).items():
                setattr(lead, k, v)
            lead.last_scored_at = max(now, lead.first_matched_at)
            new_status = lead.status
            if ev.eligible and lead.status in ("expired", "withdrawn"):
                new_status = "active"
            elif not ev.eligible and lead.status == "active":
                new_status = "expired" if ev.expired else "withdrawn"
            if not ev.eligible:
                report.excluded_ineligible += 1
            if new_status != lead.status:
                lead.status, lead.status_changed_at = new_status, now
                report.leads_expired += new_status == "expired"
                report.leads_withdrawn += new_status == "withdrawn"
            report.leads_updated += 1

    def _scores(self, ev: Evaluation) -> dict:
        return {"intent_score": ev.intent.score, "compatibility_score": ev.compatibility.score,
                "freshness_score": ev.freshness.score, "score": ev.score, "tier": ev.tier,
                "score_breakdown": ev.breakdown, "scoring_version": self.cfg.version}

    # -------------------------------------------------------------------------------------- run
    def run(self, *, trigger: str = "manual", creator_ids: list[uuid.UUID] | None = None,
            event_ids: list[uuid.UUID] | None = None, exhaustive: bool = False, now: datetime | None = None,
            persist: bool = True) -> RunReport:
        now = now or datetime.now(UTC)
        started = time.monotonic()
        report = RunReport()
        with self.sessions() as s:
            version = get_active(s)
        if persist:
            with self.sessions() as s, s.begin():
                run = MatchingRun(trigger=trigger, scoring_version=self.cfg.version, status="running",
                                  embedding_version_id=version.id if version else None, started_at=now,
                                  scope={"creator_ids": [str(c) for c in creator_ids or []],
                                         "event_ids": [str(e) for e in event_ids or []], "exhaustive": exhaustive})
                s.add(run)
                s.flush()
                report.run_id = run.id
        try:
            with self.sessions() as s:
                selected = select_creators(s, creator_ids)
            report.creators_selected = len(selected)
            if self.embedder is not None and version is not None:
                for kind, ids in (("events", event_ids), ("creators", selected)):
                    try:
                        r = emb.refresh(self.sessions, self.embedder, version, kind, ids)
                        report.embeddings_generated += r.embedded
                        report.failures += r.failed
                        report.errors += r.errors
                    except emb.IncompatibleEmbedding as exc:
                        report.failures += 1
                        report.errors.append(f"embeddings: {exc}"[:200])
                        logger.error(kv("matching.embeddings.incompatible"))
            ctx = self.event_context(now)
            report.eligible_events = len(ctx.eligible)
            if persist:
                self.persist_intents(ctx, now)
            if event_ids is not None:  # event-scoped run: only these events (plus nothing else) per creator
                keep = set(event_ids)
                ctx.eligible = [e for e in ctx.eligible if e in keep]
            for cid in selected:
                try:
                    with self.sessions() as s, s.begin():
                        creator = load_creator_facts(s, [cid]).get(cid)
                        if creator is None:
                            continue
                        existing = [e for e in s.scalars(text("SELECT event_id FROM leads WHERE creator_id = :c"),
                                                         {"c": cid})
                                    if event_ids is None or e in set(event_ids)]
                        evaluations, _ = self.score_creator(s, creator, version, ctx, now, existing, exhaustive)
                        report.candidates_retrieved += len(evaluations)
                        report.evaluations[cid] = [e for e in evaluations if e.eligible]
                        if persist:
                            self.upsert_leads(s, cid, evaluations, now, report)
                    report.creators_processed += 1
                except Exception as exc:  # one creator never stops the run
                    report.failures += 1
                    report.errors.append(f"creator: {_sanitize(exc)}")
                    logger.error(kv("matching.creator.failed", error=type(exc).__name__))
            report.status = "partial" if report.failures else "completed"
        except Exception as exc:
            report.status = "failed"
            report.failures += 1
            report.errors.append(f"run: {_sanitize(exc)}")
            logger.exception(kv("matching.run.failed", error=type(exc).__name__))
        report.duration_ms = int((time.monotonic() - started) * 1000)
        if persist and report.run_id:
            with self.sessions() as s, s.begin():
                run = s.get(MatchingRun, report.run_id)
                run.status = report.status
                run.finished_at = datetime.now(UTC)
                run.duration_ms = report.duration_ms
                for k, v in report.counts().items():
                    setattr(run, k, v)
                run.error_summary = "; ".join(sorted(set(report.errors)))[:1000] or None
        logger.info(kv("matching.run.finish", run_id=report.run_id, status=report.status,
                       scoring_version=self.cfg.version, duration_ms=report.duration_ms, **report.counts()))
        return report
