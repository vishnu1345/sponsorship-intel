"""Backfill / re-embedding jobs, coverage and activation.

* Bounded batches with keyset pagination; model inference never runs inside a database transaction
  (read batch -> close session -> embed -> short upsert transaction).
* Idempotent: rows are upserted per (entity, version) and only rewritten when the input changed
  (input_hash / pipeline_version) or on an explicit rebuild.
* A failing batch is retried (bounded, with backoff) and then skipped and counted; nothing that is
  already stored is removed, so a failed run never destroys embeddings.
* Progress is logged per batch (`embeddings.backfill.batch done=/total=`); `coverage()` reports the state.
"""

from __future__ import annotations

import logging
import threading
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field

from sqlalchemy import text
from sqlalchemy.orm import Session, sessionmaker

from app.crawler.logfmt import kv
from app.embeddings.inputs import (
    ARTICLE_PIPELINE,
    BRAND_PIPELINE,
    NICHE_PIPELINE,
    EntityInput,
    brand_inputs,
    niche_inputs,
)
from app.embeddings.versions import EmbeddingVersionInfo, VersionError, get_active, get_by_key, set_thresholds
from app.processing.embeddings import EmbeddingProvider, build_input, input_hash, vector_literal

logger = logging.getLogger("app.embeddings")

KINDS = ("articles", "brands", "niches")
PROCESSING_LOCK_KEY = 0x5349_5250_0002  # same key as app.processing.service: activation waits for persists


@dataclass
class BackfillReport:
    kind: str
    version: str
    total: int = 0          # rows that needed an embedding in this run
    embedded: int = 0       # inserted or rewritten
    unchanged: int = 0      # upsert found an identical input already stored
    failed: int = 0
    truncated: int = 0
    batches: int = 0
    seconds: float = 0.0
    errors: list[str] = field(default_factory=list)

    def line(self) -> str:
        return (f"{self.kind}: total={self.total} embedded={self.embedded} unchanged={self.unchanged} "
                f"failed={self.failed} truncated={self.truncated} batches={self.batches} seconds={self.seconds:.1f}")


def check_provider(provider: EmbeddingProvider, version: EmbeddingVersionInfo) -> None:
    if (provider.model_name, provider.model_revision) != (version.model_name, version.model_revision):
        raise VersionError(f"loaded model {provider.model_name}@{provider.model_revision[:12]} is not "
                           f"version {version.short}")
    if provider.dimensions != version.dimensions:
        raise VersionError(f"model produces {provider.dimensions} dimensions, version expects {version.dimensions}")


def _embed_with_retry(provider: EmbeddingProvider, texts: list[str], retries: int,
                      sleep: Callable[[float], None]) -> list[list[float]]:
    for attempt in range(retries + 1):
        try:
            vectors = provider.embed(texts)
            if len(vectors) != len(texts):
                raise RuntimeError(f"provider returned {len(vectors)} vectors for {len(texts)} inputs")
            return vectors
        except Exception:
            if attempt == retries:
                raise
            sleep(2 ** attempt)
    raise AssertionError("unreachable")


# ------------------------------------------------------------------------------------------- articles
def backfill_articles(sessions: sessionmaker[Session], provider: EmbeddingProvider, version: EmbeddingVersionInfo, *,
                      batch_size: int = 64, limit: int | None = None, rebuild: bool = False, retries: int = 2,
                      stop: threading.Event | None = None, sleep: Callable[[float], None] = time.sleep) -> BackfillReport:
    """Embed completed articles that have no embedding for `version` (all of them with rebuild=True)."""
    check_provider(provider, version)
    report = BackfillReport("articles", version.key)
    started = time.monotonic()
    where_missing = "" if rebuild else (
        "AND NOT EXISTS (SELECT 1 FROM article_embeddings e WHERE e.article_id = a.id "
        "AND e.embedding_version_id = :v AND e.pipeline_version = :p)")
    with sessions() as s:
        report.total = s.execute(text(f"SELECT count(*) FROM articles a WHERE a.processing_status = 'completed' "
                                      f"{where_missing}"), {"v": version.id, "p": ARTICLE_PIPELINE}).scalar_one()
    if limit is not None:
        report.total = min(report.total, limit)
    last_id = uuid.UUID(int=0)
    done = 0
    while done < report.total and not (stop and stop.is_set()):
        with sessions() as s:
            batch = s.execute(text(f"""
                SELECT a.id, a.title, a.summary FROM articles a
                WHERE a.processing_status = 'completed' AND a.id > :last {where_missing}
                ORDER BY a.id LIMIT :n
            """), {"last": last_id, "n": min(batch_size, report.total - done), "v": version.id,
                   "p": ARTICLE_PIPELINE}).all()
        if not batch:
            break
        last_id = batch[-1][0]
        done += len(batch)
        report.batches += 1
        inputs = [build_input(provider, title, summary) for _, title, summary in batch]
        try:
            vectors = _embed_with_retry(provider, [i.text for i in inputs], retries, sleep)
        except Exception as exc:
            report.failed += len(batch)
            report.errors.append(f"embed: {type(exc).__name__}")
            logger.error(kv("embeddings.backfill.batch_failed", kind="articles", version=version.key,
                            articles=len(batch), error=type(exc).__name__))
            continue
        try:
            with sessions() as s, s.begin():
                for (article_id, _, _), emb_input, vector in zip(batch, inputs, vectors, strict=True):
                    changed = s.execute(text("""
                        INSERT INTO article_embeddings (id, article_id, model_name, model_revision, dimensions,
                            embedding, input_hash, embedding_version_id, pipeline_version)
                        VALUES (:id, :a, :m, :r, :d, CAST(:vec AS vector), :h, :v, :p)
                        ON CONFLICT ON CONSTRAINT uq_article_embeddings_article_model DO UPDATE
                        SET embedding = EXCLUDED.embedding, input_hash = EXCLUDED.input_hash,
                            pipeline_version = EXCLUDED.pipeline_version, created_at = now()
                        WHERE :rebuild OR article_embeddings.input_hash IS DISTINCT FROM EXCLUDED.input_hash
                           OR article_embeddings.pipeline_version IS DISTINCT FROM EXCLUDED.pipeline_version
                        RETURNING id
                    """), {"id": uuid.uuid4(), "a": article_id, "m": version.model_name, "r": version.model_revision,
                           "d": len(vector), "vec": vector_literal(vector), "h": emb_input.input_hash,
                           "v": version.id, "p": ARTICLE_PIPELINE, "rebuild": rebuild}).scalar()
                    if changed is None:
                        report.unchanged += 1
                    else:
                        report.embedded += 1
                    report.truncated += emb_input.truncated
        except Exception as exc:
            report.failed += len(batch)
            report.errors.append(f"persist: {type(exc).__name__}")
            logger.error(kv("embeddings.backfill.batch_failed", kind="articles", version=version.key,
                            articles=len(batch), error=type(exc).__name__, stage="persist"))
            continue
        logger.info(kv("embeddings.backfill.batch", kind="articles", version=version.key, done=done,
                       total=report.total, embedded=report.embedded, failed=report.failed))
    report.seconds = time.monotonic() - started
    logger.info(kv("embeddings.backfill.finish", kind="articles", version=version.key, **_fields(report)))
    return report


# ------------------------------------------------------------------------------------- brands / niches
_ENTITY = {
    "brands": ("brand_embeddings", "brand_id", BRAND_PIPELINE, brand_inputs),
    "niches": ("niche_embeddings", "niche_id", NICHE_PIPELINE, niche_inputs),
}


def _stored(s: Session, table: str, owner: str, version_id: int) -> dict[uuid.UUID, tuple[str, str]]:
    return {r[0]: (r[1], r[2]) for r in s.execute(text(
        f"SELECT {owner}, input_hash, pipeline_version FROM {table} WHERE embedding_version_id = :v"),
        {"v": version_id})}


def pending_entities(s: Session, kind: str, version: EmbeddingVersionInfo) -> tuple[list[EntityInput], int, int]:
    """(inputs needing an embedding, missing count, stale count) for active brands/niches."""
    table, owner, pipeline, build = _ENTITY[kind]
    inputs = build(s)
    stored = _stored(s, table, owner, version.id)
    todo, missing, stale = [], 0, 0
    for item in inputs:
        current = stored.get(item.entity_id)
        if current is None:
            missing += 1
            todo.append(item)
        elif current != (item.hash_for(version.model_name, version.model_revision), pipeline):
            stale += 1
            todo.append(item)
    return todo, missing, stale


def backfill_entities(sessions: sessionmaker[Session], provider: EmbeddingProvider, version: EmbeddingVersionInfo,
                      kind: str, *, batch_size: int = 64, rebuild: bool = False, retries: int = 2,
                      stop: threading.Event | None = None, sleep: Callable[[float], None] = time.sleep,
                      quiet: bool = False) -> BackfillReport:
    """Embed active brands or niches whose embedding is missing or stale (all with rebuild=True)."""
    check_provider(provider, version)
    table, owner, pipeline, build = _ENTITY[kind]
    report = BackfillReport(kind, version.key)
    started = time.monotonic()
    with sessions() as s:
        todo = build(s) if rebuild else pending_entities(s, kind, version)[0]
    report.total = len(todo)
    for start in range(0, len(todo), batch_size):
        if stop and stop.is_set():
            break
        batch = todo[start:start + batch_size]
        report.batches += 1
        texts, truncated = [], []
        for item in batch:
            cut = provider.truncate_to_tokens(item.text, provider.max_input_tokens)
            texts.append(cut)
            truncated.append(cut != item.text)
        try:
            vectors = _embed_with_retry(provider, texts, retries, sleep)
        except Exception as exc:
            report.failed += len(batch)
            report.errors.append(f"embed: {type(exc).__name__}")
            logger.error(kv("embeddings.backfill.batch_failed", kind=kind, version=version.key, rows=len(batch),
                            error=type(exc).__name__))
            continue
        try:
            with sessions() as s, s.begin():
                for item, vector, cut in zip(batch, vectors, truncated, strict=True):
                    s.execute(text(f"""
                        INSERT INTO {table} (id, {owner}, embedding_version_id, model_name, model_revision, dimensions,
                                             embedding, input_text, input_hash, truncated, pipeline_version)
                        VALUES (:id, :o, :v, :m, :r, :d, CAST(:vec AS vector), :t, :h, :tr, :p)
                        ON CONFLICT ON CONSTRAINT uq_{table}_{owner.removesuffix('_id')}_version DO UPDATE
                        SET embedding = EXCLUDED.embedding, input_text = EXCLUDED.input_text,
                            input_hash = EXCLUDED.input_hash, truncated = EXCLUDED.truncated,
                            pipeline_version = EXCLUDED.pipeline_version, created_at = now()
                    """), {"id": uuid.uuid4(), "o": item.entity_id, "v": version.id, "m": version.model_name,
                           "r": version.model_revision, "d": len(vector), "vec": vector_literal(vector),
                           "t": item.text, "h": item.hash_for(version.model_name, version.model_revision),
                           "tr": cut, "p": pipeline})
                    report.embedded += 1
                    report.truncated += cut
        except Exception as exc:
            report.failed += len(batch)
            report.errors.append(f"persist: {type(exc).__name__}")
            logger.error(kv("embeddings.backfill.batch_failed", kind=kind, version=version.key, rows=len(batch),
                            error=type(exc).__name__, stage="persist"))
            continue
    report.seconds = time.monotonic() - started
    if report.total or not quiet:
        logger.info(kv("embeddings.backfill.finish", kind=kind, version=version.key, **_fields(report)))
    return report


def _fields(r: BackfillReport) -> dict:
    return {"total": r.total, "embedded": r.embedded, "unchanged": r.unchanged, "failed": r.failed,
            "truncated": r.truncated, "batches": r.batches, "seconds": round(r.seconds, 2)}


# ------------------------------------------------------------------------------------------- coverage
@dataclass(frozen=True)
class Coverage:
    version: str
    status: str
    kind: str
    total: int       # completed articles / active brands / active niches
    embedded: int    # current (not stale) embeddings for those rows
    missing: int
    stale: int       # embedded, but the input or pipeline version changed since

    @property
    def percent(self) -> float:
        return 100.0 if self.total == 0 else round(100.0 * self.embedded / self.total, 1)

    @property
    def complete(self) -> bool:
        return self.missing == 0 and self.stale == 0


def coverage(s: Session, version: EmbeddingVersionInfo) -> list[Coverage]:
    row = s.execute(text("""
        SELECT count(*),
               count(*) FILTER (WHERE EXISTS (SELECT 1 FROM article_embeddings e WHERE e.article_id = a.id
                                              AND e.embedding_version_id = :v)),
               count(*) FILTER (WHERE EXISTS (SELECT 1 FROM article_embeddings e WHERE e.article_id = a.id
                                              AND e.embedding_version_id = :v AND e.pipeline_version <> :p))
        FROM articles a WHERE a.processing_status = 'completed'
    """), {"v": version.id, "p": ARTICLE_PIPELINE}).one()
    total, with_any, stale = row
    out = [Coverage(version.key, version.status, "articles", total, with_any - stale, total - with_any, stale)]
    for kind in ("brands", "niches"):
        table, owner, _, build = _ENTITY[kind]
        n = len(build(s))
        _, missing, stale = pending_entities(s, kind, version)
        out.append(Coverage(version.key, version.status, kind, n, n - missing - stale, missing, stale))
    return out


def bad_vectors(s: Session, version: EmbeddingVersionInfo) -> int:
    """Stored vectors of this version that are not unit length (validation before activation)."""
    return sum(s.execute(text(
        f"SELECT count(*) FROM {table} WHERE embedding_version_id = :v AND abs(vector_norm(embedding) - 1) > 1e-3"),
        {"v": version.id}).scalar_one() for table in ("article_embeddings", "brand_embeddings", "niche_embeddings"))


# ------------------------------------------------------------------------------------------ activation
@dataclass
class Activation:
    activated: str
    retired: str | None
    coverage: list[Coverage]


def activate(sessions: sessionmaker[Session], key: str, *, duplicate_threshold: float | None = None,
             event_threshold: float | None = None) -> Activation:
    """Make `key` the active version. Refused unless every completed article, active brand and active
    niche has a current embedding of that version, all its vectors are unit length, and both thresholds are
    set (explicitly calibrated for this model: they are never copied from another version).
    Runs under the processing lock, so no article is persisted half-way through the switch."""
    with sessions() as s, s.begin():
        s.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": PROCESSING_LOCK_KEY})
        version = get_by_key(s, key)
        if version is None:
            raise VersionError(f"unknown version {key!r}")
        if version.status == "active":
            raise VersionError(f"{key} is already active")
        if duplicate_threshold is not None or event_threshold is not None:
            set_thresholds(s, version, duplicate=duplicate_threshold, event=event_threshold)
            version = get_by_key(s, key)
        if version.duplicate_similarity_threshold is None or version.event_similarity_threshold is None:
            raise VersionError(f"{key} has no calibrated thresholds: pass --duplicate-threshold and "
                               "--event-threshold (see `calibrate`)")
        cov = coverage(s, version)
        incomplete = [c for c in cov if not c.complete]
        if incomplete:
            raise VersionError("coverage incomplete: " + "; ".join(
                f"{c.kind} missing={c.missing} stale={c.stale}" for c in incomplete) + " (run backfill first)")
        if (bad := bad_vectors(s, version)) != 0:
            raise VersionError(f"{bad} stored vectors are not unit length; rebuild this version")
        previous = get_active(s)
        if previous is not None:
            s.execute(text("UPDATE embedding_versions SET status = 'retired', retired_at = now() WHERE id = :id"),
                      {"id": previous.id})
        s.execute(text("UPDATE embedding_versions SET status = 'active', activated_at = now(), retired_at = NULL "
                       "WHERE id = :id"), {"id": version.id})
    logger.warning(kv("embeddings.version.activated", version=key, retired=previous.key if previous else None))
    return Activation(key, previous.key if previous else None, cov)


def purge(sessions: sessionmaker[Session], key: str) -> dict[str, int]:
    """Delete the stored vectors of a RETIRED version (irreversible; the version row is kept)."""
    with sessions() as s, s.begin():
        version = get_by_key(s, key)
        if version is None or version.status != "retired":
            raise VersionError("only a retired version can be purged")
        counts = {t: s.execute(text(f"DELETE FROM {t} WHERE embedding_version_id = :v"), {"v": version.id}).rowcount
                  for t in ("article_embeddings", "brand_embeddings", "niche_embeddings")}
    logger.warning(kv("embeddings.version.purged", version=key, **counts))
    return counts
