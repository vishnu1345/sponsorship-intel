"""Event CANDIDATE grouping: articles about the same brand that look like the same announcement.

Conservative by construction:
  * only articles with a brand link (article_brands) are considered, per brand;
  * a grouping needs >= 2 articles; since Phase 15B a lone article creates an event only when the signal
    pipeline (app.signals) classified it as a commercial activity the brand is responsible for (allow_single);
  * an article joins an existing event only if its cosine similarity to the event's
    REPRESENTATIVE article (not to any member) is >= EVENT_SIMILARITY_THRESHOLD and the
    representative is within EVENT_WINDOW_HOURS. Comparing with one fixed article prevents chains
    of weak similarity (A~B, B~C, but A!~C) from merging unrelated announcements;
  * otherwise a new event is created only with the most similar not-yet-grouped article of that
    brand passing the same tests; the earlier of the two becomes the representative;
  * sharing a brand within the window is never enough on its own.

name = the representative article's title, description = its summary, both verbatim (no
generated text). status is always 'candidate': not verified, not a sponsorship opportunity.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.processing.duplicates import clamp_similarity


@dataclass(frozen=True)
class EventAction:
    action: str  # created | joined | already_member
    event_id: uuid.UUID
    brand_id: uuid.UUID
    similarity: float | None = None
    partner_article_id: uuid.UUID | None = None


def assign_event(session: Session, *, article_id: uuid.UUID, brand_id: uuid.UUID, effective_at: datetime,
                 vector: str, model_name: str, model_revision: str, window_hours: float,
                 threshold: float, allow_single: bool = False) -> EventAction | None:
    """allow_single (Phase 15B, app.signals): the article carries a classified signal for which this brand is the
    responsible party, so it may establish an event on its own (origin single_source) when nothing similar exists.
    Joining / pairing rules are unchanged; eligibility is decided separately (app.signals.eligibility)."""
    existing = session.execute(
        text("SELECT event_id FROM event_articles WHERE brand_id = :b AND article_id = :a"),
        {"b": brand_id, "a": article_id},
    ).scalar()
    if existing is not None:
        return EventAction("already_member", existing, brand_id)

    window = timedelta(hours=window_hours)
    params = {"b": brand_id, "a": article_id, "vec": vector, "model": model_name, "revision": model_revision,
              "t_from": effective_at - window, "t_to": effective_at + window, "max_distance": 1 - threshold}

    # 1. Join the best-matching existing event (similarity to its representative only).
    best = session.execute(
        text("""
            SELECT ev.id, 1 - (re.embedding <=> CAST(:vec AS vector)) AS similarity,
                   COALESCE(ra.published_at, ra.fetched_at) AS rep_at
            FROM events ev
            JOIN articles ra ON ra.id = ev.representative_article_id
            JOIN article_embeddings re
              ON re.article_id = ra.id AND re.model_name = :model AND re.model_revision = :revision
            WHERE ev.brand_id = :b
              AND ev.embedding_model = :model AND ev.embedding_model_revision = :revision
              AND COALESCE(ra.published_at, ra.fetched_at) BETWEEN :t_from AND :t_to
              AND (re.embedding <=> CAST(:vec AS vector)) <= :max_distance
            ORDER BY re.embedding <=> CAST(:vec AS vector), ev.id
            LIMIT 1
        """),
        params,
    ).first()
    if best is not None:
        event_id, similarity, _ = best
        similarity = clamp_similarity(similarity)
        _add_member(session, event_id, article_id, brand_id, False, similarity)
        session.execute(
            text("""
                UPDATE events SET first_seen_at = LEAST(first_seen_at, :t), last_seen_at = GREATEST(last_seen_at, :t),
                                  needs_evaluation = true, updated_at = now()
                WHERE id = :e
            """),
            {"t": effective_at, "e": event_id},
        )
        return EventAction("joined", event_id, brand_id, similarity)

    # 2. Otherwise pair with the most similar ungrouped article of the same brand.
    partner = session.execute(
        text("""
            SELECT a.id, 1 - (e.embedding <=> CAST(:vec AS vector)) AS similarity,
                   COALESCE(a.published_at, a.fetched_at) AS eff, a.title, a.summary
            FROM article_brands ab
            JOIN articles a ON a.id = ab.article_id
            JOIN article_embeddings e
              ON e.article_id = a.id AND e.model_name = :model AND e.model_revision = :revision
            WHERE ab.brand_id = :b AND a.id <> :a AND a.processing_status = 'completed'
              AND COALESCE(a.published_at, a.fetched_at) BETWEEN :t_from AND :t_to
              AND NOT EXISTS (SELECT 1 FROM event_articles x WHERE x.brand_id = :b AND x.article_id = a.id)
              AND (e.embedding <=> CAST(:vec AS vector)) <= :max_distance
            ORDER BY e.embedding <=> CAST(:vec AS vector), a.id
            LIMIT 1
        """),
        params,
    ).first()
    if partner is None:
        if not allow_single:
            return None
        rep = session.execute(text("SELECT title, summary FROM articles WHERE id = :id"), {"id": article_id}).one()
        event_id = uuid.uuid4()
        session.execute(
            text("""
                INSERT INTO events (id, brand_id, name, description, status, origin, representative_article_id,
                                    embedding_model, embedding_model_revision, first_seen_at, last_seen_at)
                VALUES (:id, :b, :name, :description, 'candidate', 'single_source', :rep, :model, :revision, :t, :t)
            """),
            {"id": event_id, "b": brand_id, "name": rep.title, "description": rep.summary, "rep": article_id,
             "model": model_name, "revision": model_revision, "t": effective_at},
        )
        _add_member(session, event_id, article_id, brand_id, True, 1.0)
        return EventAction("created", event_id, brand_id, None)
    partner_id, similarity, partner_at, _, _ = partner
    similarity = clamp_similarity(similarity)
    # Representative: the earlier report (ties: smaller id), so the name reflects the first article.
    rep_id = partner_id if (partner_at, str(partner_id)) <= (effective_at, str(article_id)) else article_id
    rep = session.execute(text("SELECT title, summary FROM articles WHERE id = :id"), {"id": rep_id}).one()
    event_id = uuid.uuid4()
    session.execute(
        text("""
            INSERT INTO events (id, brand_id, name, description, status, representative_article_id,
                                embedding_model, embedding_model_revision, first_seen_at, last_seen_at)
            VALUES (:id, :b, :name, :description, 'candidate', :rep, :model, :revision, :first, :last)
        """),
        {"id": event_id, "b": brand_id, "name": rep.title, "description": rep.summary, "rep": rep_id,
         "model": model_name, "revision": model_revision, "first": min(partner_at, effective_at),
         "last": max(partner_at, effective_at)},
    )
    _add_member(session, event_id, rep_id, brand_id, True, 1.0)
    other = article_id if rep_id == partner_id else partner_id
    _add_member(session, event_id, other, brand_id, False, similarity)
    return EventAction("created", event_id, brand_id, similarity, partner_id)


def _add_member(session: Session, event_id: uuid.UUID, article_id: uuid.UUID, brand_id: uuid.UUID,
                representative: bool, similarity: float | None) -> None:
    session.execute(
        text("""
            INSERT INTO event_articles (event_id, article_id, brand_id, is_representative, similarity_to_representative)
            VALUES (:e, :a, :b, :rep, :sim)
            ON CONFLICT DO NOTHING
        """),
        {"e": event_id, "a": article_id, "b": brand_id, "rep": representative, "sim": similarity},
    )
