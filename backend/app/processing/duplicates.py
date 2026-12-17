"""Duplicate detection beyond the crawler's URL uniqueness. Non-destructive: nothing is deleted
or merged; relationships are stored in article_duplicate_links.

For a newly processed article X with effective time t (published_at, else fetched_at), every
previously processed article Y (status completed, embedding from the SAME model and revision,
Y != X) with |t_Y - t| <= DUPLICATE_WINDOW_HOURS is a match if:

  exact_content       Y.content_hash = X.content_hash (crawler's sha256 of title + summary)
  exact_title         Y.normalized_title = X.normalized_title and the title has at least
                      DUPLICATE_MIN_TITLE_WORDS words (generic titles such as "Editorial" are
                      ignored)
  semantic_candidate  cosine similarity >= DUPLICATE_SIMILARITY_THRESHOLD (exact pgvector scan)

One link per unordered pair; the strongest type wins (exact_content > exact_title > semantic).
similarity_score holds the cosine similarity of the two embeddings for every type.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import text
from sqlalchemy.orm import Session

MAX_LINKS_PER_ARTICLE = 50
_RANK = {"exact_content": 0, "exact_title": 1, "semantic_candidate": 2}


@dataclass(frozen=True)
class DuplicateMatch:
    related_article_id: uuid.UUID
    match_type: str
    similarity: float


def clamp_similarity(value: float) -> float:
    return max(-1.0, min(1.0, float(value)))


def find_duplicates(session: Session, *, article_id: uuid.UUID, content_hash: str, normalized_title: str,
                    effective_at: datetime, vector: str, model_name: str, model_revision: str,
                    window_hours: float, similarity_threshold: float, min_title_words: int) -> list[DuplicateMatch]:
    window = timedelta(hours=window_hours)
    title_ok = len(normalized_title.split()) >= min_title_words
    rows = session.execute(
        text("""
            SELECT a.id,
                   a.content_hash = :hash AS same_content,
                   (:title_ok AND a.normalized_title = :ntitle) AS same_title,
                   1 - (e.embedding <=> CAST(:vec AS vector)) AS similarity
            FROM articles a
            JOIN article_embeddings e
              ON e.article_id = a.id AND e.model_name = :model AND e.model_revision = :revision
            WHERE a.id <> :id
              AND a.processing_status = 'completed'
              AND COALESCE(a.published_at, a.fetched_at) BETWEEN :t_from AND :t_to
              AND (a.content_hash = :hash
                   OR (:title_ok AND a.normalized_title = :ntitle)
                   OR (e.embedding <=> CAST(:vec AS vector)) <= :max_distance)
            ORDER BY e.embedding <=> CAST(:vec AS vector), a.id
            LIMIT :limit
        """),
        {"hash": content_hash, "title_ok": title_ok, "ntitle": normalized_title, "vec": vector,
         "model": model_name, "revision": model_revision, "id": article_id,
         "t_from": effective_at - window, "t_to": effective_at + window,
         "max_distance": 1 - similarity_threshold, "limit": MAX_LINKS_PER_ARTICLE},
    ).all()
    matches = []
    for related_id, same_content, same_title, similarity in rows:
        match_type = "exact_content" if same_content else "exact_title" if same_title else "semantic_candidate"
        matches.append(DuplicateMatch(related_id, match_type, clamp_similarity(similarity)))
    return sorted(matches, key=lambda m: (_RANK[m.match_type], -m.similarity, str(m.related_article_id)))


def store_duplicate_links(session: Session, article_id: uuid.UUID, matches: list[DuplicateMatch]) -> list[DuplicateMatch]:
    """Insert one link per pair; an existing link for the pair (either direction) is kept.
    Returns the links actually created."""
    created = []
    for match in matches:
        inserted = session.execute(
            text("""
                INSERT INTO article_duplicate_links (id, article_id, related_article_id, match_type, similarity_score)
                VALUES (:id, :a, :b, :type, :score)
                ON CONFLICT ((LEAST(article_id, related_article_id)), (GREATEST(article_id, related_article_id)))
                DO NOTHING
                RETURNING id
            """),
            {"id": uuid.uuid4(), "a": article_id, "b": match.related_article_id, "type": match.match_type,
             "score": match.similarity},
        ).scalar()
        if inserted is not None:
            created.append(match)
    return created
