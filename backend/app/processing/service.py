"""ArticleProcessor: queue claiming, recovery, retries and the per-article persist transaction.

Concurrency model
  * Claiming: `SELECT ... FOR UPDATE SKIP LOCKED` + `UPDATE ... status='processing'` in one short
    transaction, so concurrent workers never claim the same article. Each claim is stamped with
    processing_claimed_at; a worker only persists results while the article still carries ITS stamp.
  * Model inference (embeddings, NER) runs with no transaction open.
  * Persist: one short transaction per article that first takes
    `pg_advisory_xact_lock(PROCESSING_LOCK_KEY)`. Duplicate and event decisions read other articles'
    results, so persists are serialized across workers: two near-identical articles processed by
    two workers at the same time still see each other, and cannot open two events for one story.
Failure handling
  * A failing article is rolled back (nothing partial is stored) and marked `failed` with a
    sanitized error; it is retried after PROCESSING_RETRY_BACKOFF_SECONDS x 2^(attempts-1) until
    PROCESSING_MAX_ATTEMPTS, then stays `failed` (`--retry-failed` re-queues it).
  * Articles left `processing` by a killed worker for longer than PROCESSING_STALE_AFTER_SECONDS are
    marked `failed` ("interrupted") and retried the same way.
  * On graceful shutdown, claimed-but-unstarted articles are released back to `pending` without
    consuming an attempt.
Embedding versions (Phase 8)
  * The processor embeds with ONE version: the active row of `embedding_versions` (the worker loads that
    model). Duplicate and event decisions use that version's vectors and calibrated thresholds.
  * Each persist re-checks, under the processing lock, that its version is still active. If another version
    was activated meanwhile, the article is released (VersionChanged) and the worker reloads the model,
    so no article is ever decided in a retired vector space.
Idempotency
  * Embeddings: unique (article, model, revision), upserted (refreshed when the input hash changes).
  * Entities: unique per (article, field, offsets, method, type), upserted; mentions that are no
    longer produced are removed (their brand links cascade). Brand links: unique (article, brand).
  * Duplicate links: unique per unordered pair. Event members: unique per (brand, article).
"""

from __future__ import annotations

import logging
import threading
import time
import uuid
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime

from sqlalchemy import text
from sqlalchemy.orm import Session, sessionmaker

from app.crawler.logfmt import kv
from app.crawler.service import sanitize_error
from app.embeddings.inputs import ARTICLE_PIPELINE
from app.embeddings.versions import EmbeddingVersionInfo, get_for_model
from app.models import EMBEDDING_DIMENSIONS
from app.normalization import normalize_name
from app.processing.config import ProcessingSettings
from app.processing.duplicates import find_duplicates, store_duplicate_links
from app.processing.embeddings import EmbeddingInput, EmbeddingProvider, build_input, vector_literal
from app.processing.entities import BrandLexicon, EntityExtractor, ExtractedEntity
from app.processing.events import assign_event

logger = logging.getLogger("app.processing")

PIPELINE_VERSION = "p6.2"  # 15E: commercial-possessive cue for NER-mislabelled brand names
PROCESSING_LOCK_KEY = 0x5349_5250_0002  # serializes persist transactions across workers


class ClaimLost(Exception):
    """The article is no longer claimed by this worker (recovered and re-claimed elsewhere)."""


class VersionChanged(Exception):
    """The processor's embedding version is no longer the active one: reload before processing more."""


@dataclass(frozen=True)
class ClaimedArticle:
    id: uuid.UUID
    title: str
    summary: str | None
    content_hash: str
    published_at: datetime | None
    fetched_at: datetime
    claimed_at: datetime
    attempts: int

    @property
    def effective_at(self) -> datetime:
        return self.published_at or self.fetched_at


@dataclass
class BatchResult:
    claimed: int = 0
    completed: int = 0
    failed: int = 0
    released: int = 0
    claim_lost: int = 0
    version_changed: bool = False
    embeddings: int = 0
    truncated_inputs: int = 0
    duplicates: Counter = field(default_factory=Counter)
    entities: int = 0
    unresolved: int = 0
    ambiguous: int = 0
    brand_links: int = 0
    events_created: int = 0
    events_joined: int = 0
    duration_ms: int = 0


@dataclass
class CycleResult:
    recovered: int = 0
    batches: list[BatchResult] = field(default_factory=list)
    entity_embeddings: int = 0
    after_batches: object = None  # result of the post-processing hook (Phase 15A brand discovery), if any

    @property
    def version_changed(self) -> bool:
        return any(b.version_changed for b in self.batches)

    def total(self, name: str) -> int:
        return sum(getattr(b, name) for b in self.batches)


class ArticleProcessor:
    def __init__(self, session_factory: sessionmaker[Session], settings: ProcessingSettings,
                 embedder: EmbeddingProvider, extractor: EntityExtractor, *,
                 version: EmbeddingVersionInfo | None = None,
                 stop_event: threading.Event | None = None,
                 monotonic: Callable[[], float] = time.monotonic) -> None:
        if embedder.dimensions != EMBEDDING_DIMENSIONS:
            raise ValueError(f"embedding model has {embedder.dimensions} dimensions; the schema stores "
                             f"{EMBEDDING_DIMENSIONS}. A different model needs a new column/table (migration).")
        if version is None:
            with session_factory() as session:
                version = get_for_model(session, embedder.model_name, embedder.model_revision)
            if version is None:
                raise ValueError(f"{embedder.model_name}@{embedder.model_revision} is not a registered embedding "
                                 "version (python -m app.embeddings register)")
        if (version.model_name, version.model_revision) != (embedder.model_name, embedder.model_revision):
            raise ValueError("the embedding provider does not match the embedding version")
        self.embedding_version = version
        self.duplicate_threshold = settings.duplicate_similarity_threshold or version.duplicate_similarity_threshold
        self.event_threshold = settings.event_similarity_threshold or version.event_similarity_threshold
        if self.duplicate_threshold is None or self.event_threshold is None:
            raise ValueError(f"embedding version {version.key} has no calibrated duplicate/event thresholds")
        self.session_factory = session_factory
        self.settings = settings
        self.embedder = embedder
        self.extractor = extractor
        self.stop = stop_event or threading.Event()
        self.monotonic = monotonic
        # Phase 15A: called once per cycle after the batches and BEFORE entity embeddings are refreshed (so brands it
        # registers are embedded in the same cycle). Failures are logged and never block article processing.
        self.after_batches: Callable[[], object] | None = None
        self.version = (f"{PIPELINE_VERSION};emb={embedder.model_name}@{embedder.model_revision[:12]};"
                        f"ner={extractor.model_id}")

    # ------------------------------------------------------------------ queue management
    def recover_stale(self) -> int:
        with self.session_factory() as session, session.begin():
            ids = session.execute(
                text("""
                    UPDATE articles
                    SET processing_status = 'failed',
                        processing_error = 'interrupted: claim expired while processing (worker stopped or crashed)'
                    WHERE processing_status = 'processing'
                      AND processing_claimed_at < now() - make_interval(secs => :stale)
                    RETURNING id
                """),
                {"stale": self.settings.processing_stale_after_seconds},
            ).scalars().all()
        if ids:
            logger.warning(kv("processing.recovered", articles=len(ids)))
        return len(ids)

    def claim_batch(self, limit: int, cycle_started_at: datetime | None = None) -> list[ClaimedArticle]:
        """Failed articles are only retried if they failed before `cycle_started_at`, so one cycle
        never burns through every attempt of an article (even with zero backoff)."""
        with self.session_factory() as session, session.begin():
            rows = session.execute(
                text("""
                    WITH picked AS (
                        SELECT id FROM articles
                        WHERE processing_status = 'pending'
                           OR (processing_status = 'failed'
                               AND processing_attempts < :max_attempts
                               AND COALESCE(processing_claimed_at, '-infinity') <= now() - make_interval(
                                   secs => :backoff * power(2, GREATEST(processing_attempts - 1, 0)))
                               AND (CAST(:cycle_start AS timestamptz) IS NULL
                                    OR COALESCE(processing_claimed_at, '-infinity') < :cycle_start))
                        ORDER BY COALESCE(published_at, fetched_at), id
                        LIMIT :limit
                        FOR UPDATE SKIP LOCKED
                    )
                    UPDATE articles a
                    SET processing_status = 'processing',
                        processing_attempts = a.processing_attempts + 1,
                        processing_claimed_at = clock_timestamp()
                    FROM picked WHERE a.id = picked.id
                    RETURNING a.id, a.title, a.summary, a.content_hash, a.published_at, a.fetched_at,
                              a.processing_claimed_at, a.processing_attempts
                """),
                {"max_attempts": self.settings.processing_max_attempts,
                 "backoff": self.settings.processing_retry_backoff_seconds, "limit": limit,
                 "cycle_start": cycle_started_at},
            ).all()
        claimed = sorted((ClaimedArticle(*row) for row in rows), key=lambda a: (a.effective_at, str(a.id)))
        if claimed:
            logger.info(kv("processing.batch.claimed", articles=len(claimed),
                           retries=sum(1 for a in claimed if a.attempts > 1)))
        return claimed

    def release(self, articles: list[ClaimedArticle]) -> int:
        released = 0
        with self.session_factory() as session, session.begin():
            for article in articles:
                released += session.execute(
                    text("""
                        UPDATE articles SET processing_status = 'pending', processing_claimed_at = NULL,
                               processing_attempts = GREATEST(processing_attempts - 1, 0)
                        WHERE id = :id AND processing_status = 'processing' AND processing_claimed_at = :claimed
                    """),
                    {"id": article.id, "claimed": article.claimed_at},
                ).rowcount
        if released:
            logger.info(kv("processing.released", articles=released, reason="shutdown"))
        return released

    def mark_failed(self, article: ClaimedArticle, stage: str, exc: BaseException) -> None:
        message = sanitize_error(f"{stage}: {type(exc).__name__}: {exc}")
        with self.session_factory() as session, session.begin():
            session.execute(
                text("""
                    UPDATE articles SET processing_status = 'failed', processing_error = :error
                    WHERE id = :id AND processing_status = 'processing' AND processing_claimed_at = :claimed
                """),
                {"id": article.id, "claimed": article.claimed_at, "error": message},
            )
        final = article.attempts >= self.settings.processing_max_attempts
        logger.error(kv("processing.article.failed", article_id=article.id, stage=stage, error=type(exc).__name__,
                        attempt=article.attempts, max_attempts=self.settings.processing_max_attempts,
                        will_retry=not final))

    def requeue(self, *, stale_versions: bool = False, failed: bool = False, since_days: int | None = None,
                limit: int | None = None, unlinked_only: bool = False) -> int:
        """Manual re-queue: completed articles from another pipeline version, and/or failed ones.
        since_days / limit / unlinked_only bound a stale-version re-queue (newest first; unlinked_only = articles
        with no brand link yet, where improved extraction can add something)."""
        count = 0
        with self.session_factory() as session, session.begin():
            if stale_versions:
                count += session.execute(
                    text("""
                        UPDATE articles SET processing_status = 'pending', processing_attempts = 0,
                               processing_claimed_at = NULL
                        WHERE id IN (
                            SELECT a.id FROM articles a
                            WHERE a.processing_status = 'completed' AND a.processing_version IS DISTINCT FROM :v
                              AND (CAST(:days AS integer) IS NULL
                                   OR COALESCE(a.published_at, a.fetched_at) >= now() - make_interval(days => :days))
                              AND (NOT :unlinked OR NOT EXISTS (SELECT 1 FROM article_brands ab
                                                                WHERE ab.article_id = a.id))
                            ORDER BY COALESCE(a.published_at, a.fetched_at) DESC
                            LIMIT :lim)
                    """),
                    {"v": self.version, "days": since_days, "unlinked": unlinked_only, "lim": limit},
                ).rowcount
            if failed:
                count += session.execute(
                    text("""
                        UPDATE articles SET processing_status = 'pending', processing_attempts = 0,
                               processing_claimed_at = NULL
                        WHERE processing_status = 'failed'
                    """)
                ).rowcount
        logger.info(kv("processing.requeued", articles=count, stale_versions=stale_versions, failed=failed))
        return count

    # ------------------------------------------------------------------ processing
    def run_cycle(self, max_batches: int | None = None) -> CycleResult:
        """Recover stale claims, then process batches until the queue is empty, `max_batches` is
        reached or a stop is requested."""
        with self.session_factory() as session:
            cycle_started_at = session.execute(text("SELECT clock_timestamp()")).scalar_one()
        result = CycleResult(recovered=self.recover_stale())
        while not self.stop.is_set() and (max_batches is None or len(result.batches) < max_batches):
            batch = self.process_batch(cycle_started_at)
            if batch is None:
                break
            result.batches.append(batch)
            if batch.version_changed:
                break
        if self.after_batches is not None and not self.stop.is_set():
            try:
                result.after_batches = self.after_batches()
            except Exception as exc:  # e.g. database briefly unavailable; retried next cycle
                logger.error(kv("processing.after_batches.failed", error=type(exc).__name__))
        if self.settings.refresh_entity_embeddings and not self.stop.is_set():
            result.entity_embeddings = self.refresh_entity_embeddings()
        logger.info(kv("processing.cycle.finish", batches=len(result.batches), recovered=result.recovered,
                       completed=result.total("completed"), failed=result.total("failed"),
                       released=result.total("released")))
        return result

    def refresh_entity_embeddings(self) -> int:
        """Embed active brands and niches whose embedding for the active version is missing or stale
        (a registry or taxonomy edit changes the input hash). Only while this version is active."""
        from app.embeddings.jobs import backfill_entities

        with self.session_factory() as session:
            active = session.execute(text("SELECT id FROM embedding_versions WHERE status = 'active'")).scalar()
        if active != self.embedding_version.id:
            return 0
        done = 0
        for kind in ("brands", "niches"):
            try:
                report = backfill_entities(self.session_factory, self.embedder, self.embedding_version, kind,
                                           batch_size=self.settings.processing_batch_size, retries=0,
                                           stop=self.stop, quiet=True)
                done += report.embedded
            except Exception as exc:  # never blocks article processing; retried next cycle
                logger.error(kv("processing.entity_embeddings.failed", kind=kind, error=type(exc).__name__))
        return done

    def process_batch(self, cycle_started_at: datetime | None = None) -> BatchResult | None:
        articles = self.claim_batch(self.settings.processing_batch_size, cycle_started_at)
        if not articles:
            return None
        started = self.monotonic()
        result = BatchResult(claimed=len(articles))
        try:
            with self.session_factory() as session:
                lexicon = BrandLexicon.load(session)
            matcher = lexicon.phrase_matcher(self.extractor.nlp)
            inputs = [build_input(self.embedder, a.title, a.summary) for a in articles]
            vectors = self.embedder.embed([i.text for i in inputs])
            if len(vectors) != len(articles):
                raise RuntimeError(f"embedding provider returned {len(vectors)} vectors for {len(articles)} inputs")
        except Exception as exc:  # model or registry failure: the whole batch is retried later
            for article in articles:
                self.mark_failed(article, "embedding", exc)
            result.failed = len(articles)
            result.duration_ms = int((self.monotonic() - started) * 1000)
            logger.info(kv("processing.batch.finish", **_batch_fields(result)))
            return result
        result.embeddings = len(vectors)
        result.truncated_inputs = sum(1 for i in inputs if i.truncated)
        logger.info(kv("processing.embeddings.generated", count=len(vectors), model=self.embedder.model_name,
                       revision=self.embedder.model_revision[:12], truncated=result.truncated_inputs))

        for index, article in enumerate(articles):
            if self.stop.is_set():
                result.released += self.release(articles[index:])
                break
            try:
                entities = self.extractor.extract(article.title, article.summary, lexicon, matcher)
            except Exception as exc:
                self.mark_failed(article, "entity_extraction", exc)
                result.failed += 1
                continue
            try:
                self._persist(article, inputs[index], vectors[index], entities, result)
                result.completed += 1
            except ClaimLost:
                result.claim_lost += 1
                logger.warning(kv("processing.article.claim_lost", article_id=article.id))
            except VersionChanged:
                result.version_changed = True
                result.released += self.release(articles[index:])
                logger.warning(kv("processing.version_changed", version=self.embedding_version.key,
                                  released=len(articles) - index))
                break
            except Exception as exc:
                self.mark_failed(article, "persist", exc)
                result.failed += 1
        result.duration_ms = int((self.monotonic() - started) * 1000)
        logger.info(kv("processing.batch.finish", **_batch_fields(result)))
        return result

    def _persist(self, article: ClaimedArticle, emb_input: EmbeddingInput, vector: list[float],
                 entities: list[ExtractedEntity], result: BatchResult) -> None:
        s = self.settings
        model, revision = self.embedder.model_name, self.embedder.model_revision
        vec = vector_literal(vector)
        normalized_title = normalize_name(article.title)
        with self.session_factory() as session, session.begin():
            session.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": PROCESSING_LOCK_KEY})
            current = session.execute(
                text("SELECT processing_status, processing_claimed_at FROM articles WHERE id = :id FOR UPDATE"),
                {"id": article.id},
            ).first()
            if current is None or current[0] != "processing" or current[1] != article.claimed_at:
                raise ClaimLost(str(article.id))
            active = session.execute(text("SELECT id FROM embedding_versions WHERE status = 'active'")).scalar()
            if active != self.embedding_version.id:
                raise VersionChanged(self.embedding_version.key)

            # 1. embedding (refreshed if the exact input changed)
            session.execute(
                text("""
                    INSERT INTO article_embeddings (id, article_id, model_name, model_revision, dimensions,
                                                    embedding, input_hash, embedding_version_id, pipeline_version)
                    VALUES (:id, :a, :m, :r, :d, CAST(:vec AS vector), :h, :v, :p)
                    ON CONFLICT ON CONSTRAINT uq_article_embeddings_article_model DO UPDATE
                    SET embedding = EXCLUDED.embedding, input_hash = EXCLUDED.input_hash,
                        pipeline_version = EXCLUDED.pipeline_version, created_at = now()
                    WHERE article_embeddings.input_hash IS DISTINCT FROM EXCLUDED.input_hash
                       OR article_embeddings.pipeline_version IS DISTINCT FROM EXCLUDED.pipeline_version
                """),
                {"id": uuid.uuid4(), "a": article.id, "m": model, "r": revision, "d": len(vector), "vec": vec,
                 "h": emb_input.input_hash, "v": self.embedding_version.id, "p": ARTICLE_PIPELINE},
            )

            # 2. duplicates
            matches = find_duplicates(
                session, article_id=article.id, content_hash=article.content_hash, normalized_title=normalized_title,
                effective_at=article.effective_at, vector=vec, model_name=model, model_revision=revision,
                window_hours=s.duplicate_window_hours, similarity_threshold=self.duplicate_threshold,
                min_title_words=s.duplicate_min_title_words,
            )
            for link in store_duplicate_links(session, article.id, matches):
                result.duplicates[link.match_type] += 1
                logger.info(kv("processing.duplicate", article_id=article.id, related_article_id=link.related_article_id,
                               match_type=link.match_type, similarity=link.similarity))

            # 3. entities (+ removal of mentions this run no longer produces)
            entity_ids: dict[ExtractedEntity, uuid.UUID] = {}
            for entity in entities:
                res = entity.resolution
                entity_ids[entity] = session.execute(
                    text("""
                        INSERT INTO article_entities (id, article_id, name, normalized_name, entity_type, spacy_label,
                            source_field, start_offset, end_offset, extraction_method, resolution, brand_id,
                            candidate_brand_ids)
                        VALUES (:id, :a, :name, :norm, :type, :label, :field, :start, :end, :method, :res, :brand,
                                CAST(:cands AS uuid[]))
                        ON CONFLICT ON CONSTRAINT uq_article_entities_mention DO UPDATE
                        SET name = EXCLUDED.name, normalized_name = EXCLUDED.normalized_name,
                            spacy_label = EXCLUDED.spacy_label, resolution = EXCLUDED.resolution,
                            brand_id = EXCLUDED.brand_id, candidate_brand_ids = EXCLUDED.candidate_brand_ids
                        RETURNING id
                    """),
                    {"id": uuid.uuid4(), "a": article.id, "name": entity.name, "norm": entity.normalized_name,
                     "type": entity.entity_type, "label": entity.spacy_label, "field": entity.source_field,
                     "start": entity.start_offset, "end": entity.end_offset, "method": entity.extraction_method,
                     "res": res.resolution, "brand": res.brand_id,
                     "cands": [str(b) for b in res.candidate_brand_ids] if res.candidate_brand_ids else None},
                ).scalar_one()
                if res.resolution == "ambiguous":
                    result.ambiguous += 1
                    logger.info(kv("processing.entity.ambiguous", article_id=article.id, mention=entity.name[:80],
                                   candidates=len(res.candidate_brand_ids or ())))
                elif res.resolution == "unresolved":
                    result.unresolved += 1
                    logger.debug(kv("processing.entity.unresolved", article_id=article.id, mention=entity.name[:80],
                                    entity_type=entity.entity_type))
            session.execute(
                text("DELETE FROM article_entities WHERE article_id = :a AND source_field <> 'content' "
                     "AND extraction_method <> 'agent_evidence' "  # 15E: verified agent mentions survive reprocessing
                     "AND NOT (id = ANY(CAST(:keep AS uuid[])))"),
                {"a": article.id, "keep": [str(i) for i in entity_ids.values()]},
            )
            # Phase 15C: full-text mentions are re-applied by the content stage after any (re)processing
            session.execute(text("UPDATE article_contents SET processed_at = NULL WHERE article_id = :a"),
                            {"a": article.id})
            result.entities += len(entities)

            # 4. brand links: first linked mention (title before summary, by offset) is the evidence
            links: dict[uuid.UUID, tuple[str, uuid.UUID]] = {}
            for entity in entities:  # already in evidence order
                res = entity.resolution
                if res.resolution == "linked" and res.brand_id not in links:
                    links[res.brand_id] = (res.link_method, entity_ids[entity])
            for brand_id, (method, evidence_id) in links.items():
                session.execute(
                    text("""
                        INSERT INTO article_brands (id, article_id, brand_id, link_method, evidence_entity_id)
                        VALUES (:id, :a, :b, :method, :evidence)
                        ON CONFLICT ON CONSTRAINT uq_article_brands_article_brand DO UPDATE
                        SET link_method = EXCLUDED.link_method, evidence_entity_id = EXCLUDED.evidence_entity_id
                    """),
                    {"id": uuid.uuid4(), "a": article.id, "b": brand_id, "method": method, "evidence": evidence_id},
                )
                logger.info(kv("processing.brand.linked", article_id=article.id, brand_id=brand_id, method=method))
            session.execute(
                text("DELETE FROM article_brands WHERE article_id = :a AND NOT (brand_id = ANY(CAST(:keep AS uuid[]))) "
                     "AND brand_id NOT IN (SELECT brand_id FROM article_entities WHERE article_id = :a "
                     "AND extraction_method = 'agent_evidence' AND resolution = 'linked' AND brand_id IS NOT NULL)"),
                {"a": article.id, "keep": [str(b) for b in links]},
            )
            result.brand_links += len(links)

            # 5. event candidates (per linked brand)
            for brand_id in links:
                action = assign_event(session, article_id=article.id, brand_id=brand_id,
                                      effective_at=article.effective_at, vector=vec, model_name=model,
                                      model_revision=revision, window_hours=s.event_window_hours,
                                      threshold=self.event_threshold)
                if action is None or action.action == "already_member":
                    continue
                if action.action == "created":
                    result.events_created += 1
                else:
                    result.events_joined += 1
                logger.info(kv(f"processing.event.{action.action}", event_id=action.event_id, brand_id=brand_id,
                               article_id=article.id, similarity=action.similarity))

            # 6. done
            session.execute(
                text("""
                    UPDATE articles SET processing_status = 'completed', processed_at = now(), processing_error = NULL,
                           processing_version = :v, normalized_title = :nt
                    WHERE id = :id
                """),
                {"v": self.version, "nt": normalized_title, "id": article.id},
            )
        logger.info(kv("processing.article.completed", article_id=article.id, entities=len(entities),
                       brands=len(links), duplicates=len(matches), truncated=emb_input.truncated))


def _batch_fields(r: BatchResult) -> dict[str, object]:
    return {"claimed": r.claimed, "completed": r.completed, "failed": r.failed, "released": r.released,
            "claim_lost": r.claim_lost, "embeddings": r.embeddings, "exact_content": r.duplicates["exact_content"],
            "exact_title": r.duplicates["exact_title"], "semantic_candidates": r.duplicates["semantic_candidate"],
            "entities": r.entities, "unresolved": r.unresolved, "ambiguous": r.ambiguous,
            "brand_links": r.brand_links, "events_created": r.events_created, "events_joined": r.events_joined,
            "duration_ms": r.duration_ms}
