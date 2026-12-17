"""Embedding version registry (table `embedding_versions`).

A version is one vector space: (model_name, model_revision). Vectors of different versions are never
compared: every similarity query filters on `embedding_version_id`. Exactly one version is ACTIVE.

Lifecycle: register (candidate) -> backfill articles/brands/niches -> calibrate thresholds -> activate
(previous active becomes retired; its vectors are kept) -> optional purge of a retired version.
Rollback = activate the previous version again (after backfilling anything it is missing).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.models import EMBEDDING_DIMENSIONS


# The two versions registered by migration 0007 (facts verified against the Hugging Face API, 2026-12-17).
MINILM = ("sentence-transformers/all-MiniLM-L6-v2", "1110a243fdf4706b3f48f1d95db1a4f5529b4d41")  # id 1
MULTILINGUAL = ("sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2",
                "e8f8c211226b894fcb81acc59f3b34ba3efd5f42")  # id 2


class VersionError(ValueError):
    pass


@dataclass(frozen=True)
class EmbeddingVersionInfo:
    id: int
    key: str
    model_name: str
    model_revision: str
    dimensions: int
    status: str
    duplicate_similarity_threshold: float | None
    event_similarity_threshold: float | None
    activated_at: datetime | None = None

    @property
    def short(self) -> str:
        return f"{self.key} ({self.model_name}@{self.model_revision[:12]})"


_COLUMNS = ("id, key, model_name, model_revision, dimensions, status, duplicate_similarity_threshold, "
            "event_similarity_threshold, activated_at")


def _one(session: Session, where: str, params: dict) -> EmbeddingVersionInfo | None:
    row = session.execute(text(f"SELECT {_COLUMNS} FROM embedding_versions WHERE {where}"), params).first()
    return EmbeddingVersionInfo(*row) if row else None


def get_active(session: Session) -> EmbeddingVersionInfo | None:
    return _one(session, "status = 'active'", {})


def get_by_key(session: Session, key: str) -> EmbeddingVersionInfo | None:
    return _one(session, "key = :k", {"k": key})


def get_by_id(session: Session, version_id: int) -> EmbeddingVersionInfo | None:
    return _one(session, "id = :i", {"i": version_id})


def get_for_model(session: Session, model_name: str, model_revision: str) -> EmbeddingVersionInfo | None:
    return _one(session, "model_name = :m AND model_revision = :r", {"m": model_name, "r": model_revision})


def list_versions(session: Session) -> list[EmbeddingVersionInfo]:
    rows = session.execute(text(f"SELECT {_COLUMNS} FROM embedding_versions ORDER BY id")).all()
    return [EmbeddingVersionInfo(*r) for r in rows]


def register(session: Session, *, key: str, model_name: str, model_revision: str, dimensions: int,
             notes: str | None = None) -> EmbeddingVersionInfo:
    """Register a candidate version. Callers verify `dimensions` by loading the model first."""
    if dimensions != EMBEDDING_DIMENSIONS:
        raise VersionError(f"model has {dimensions} dimensions; the vector columns store {EMBEDDING_DIMENSIONS}. "
                           "A model with another dimension needs new vector columns (a migration).")
    if get_by_key(session, key) or get_for_model(session, model_name, model_revision):
        raise VersionError("a version with this key or model revision is already registered")
    session.execute(text("""
        INSERT INTO embedding_versions (key, model_name, model_revision, dimensions, status, notes)
        VALUES (:k, :m, :r, :d, 'candidate', :n)
    """), {"k": key, "m": model_name, "r": model_revision, "d": dimensions, "n": notes})
    return get_by_key(session, key)  # type: ignore[return-value]


def set_thresholds(session: Session, version: EmbeddingVersionInfo, *, duplicate: float | None,
                   event: float | None) -> None:
    for name, value in (("duplicate", duplicate), ("event", event)):
        if value is not None and not 0 < value <= 1:
            raise VersionError(f"{name} threshold must be in (0, 1]")
    session.execute(text("""
        UPDATE embedding_versions
        SET duplicate_similarity_threshold = COALESCE(:dup, duplicate_similarity_threshold),
            event_similarity_threshold = COALESCE(:ev, event_similarity_threshold)
        WHERE id = :id
    """), {"dup": duplicate, "ev": event, "id": version.id})
