"""Read-only observability queries for brand discovery, shared by the admin API and the CLI. Article text appears only
as short stored quotes; nothing here fetches or executes external content."""

from __future__ import annotations

import uuid

from sqlalchemy import text
from sqlalchemy.orm import Session


def summary(s: Session) -> dict:
    last = s.execute(text("SELECT value, updated_at FROM pipeline_state WHERE key = 'brand_discovery_last_cycle'")).first()
    return {
        "candidates": dict(s.execute(text("SELECT status, count(*) FROM brand_candidates GROUP BY 1")).all()),
        "queue": s.execute(text("SELECT count(*) FROM brand_candidates WHERE needs_evaluation")).scalar(),
        "failing": s.execute(text("SELECT count(*) FROM brand_candidates WHERE last_error IS NOT NULL")).scalar(),
        "mentions": dict(s.execute(text("SELECT resolution, count(*) FROM article_entities GROUP BY 1")).all()),
        "unaggregated_unresolved": s.execute(text("""
            SELECT count(*) FROM article_entities e WHERE e.resolution = 'unresolved' AND e.extraction_method = 'spacy_ner'
              AND NOT EXISTS (SELECT 1 FROM brand_candidate_mentions m WHERE m.entity_id = e.id)""")).scalar(),
        "auto_brands": dict(s.execute(text("SELECT verification_state, count(*) FROM brands "
                                           "WHERE discovery_method = 'auto' GROUP BY 1")).all()),
        "website_verification": dict(s.execute(text("SELECT website_verification, count(*) FROM brand_candidates "
                                                    "WHERE status = 'registered' GROUP BY 1")).all()),
        "article_brand_links": s.execute(text("SELECT count(*) FROM article_brands")).scalar(),
        "articles_linked": s.execute(text("SELECT count(DISTINCT article_id) FROM article_brands")).scalar(),
        "events": s.execute(text("SELECT count(*) FROM events")).scalar(),
        "last_cycle": {"at": last.updated_at.isoformat(), **last.value} if last else None,
    }


def list_candidates(s: Session, *, status: str | None, q: str | None, limit: int, offset: int) -> tuple[list[dict], int]:
    params = {"st": status, "q": f"%{q.lower()}%" if q else None, "n": limit, "o": offset}
    where = ("WHERE (CAST(:st AS text) IS NULL OR status = :st) "
             "AND (CAST(:q AS text) IS NULL OR normalized_name LIKE :q)")
    total = s.execute(text(f"SELECT count(*) FROM brand_candidates {where}"), params).scalar() or 0
    rows = s.execute(text(f"""
        SELECT id, display_name, normalized_name, status, score, reasons, article_count, source_count, mention_count,
               identity_verification, website_verification, brand_id, policy_version, needs_evaluation, attempts,
               last_error, first_seen_at, last_seen_at, evaluated_at
        FROM brand_candidates {where}
        ORDER BY score DESC NULLS LAST, article_count DESC, display_name, id LIMIT :n OFFSET :o
    """), params).mappings().all()
    return [_jsonable(dict(r)) for r in rows], total


def candidate_detail(s: Session, candidate_id: uuid.UUID) -> dict | None:
    c = s.execute(text("SELECT * FROM brand_candidates WHERE id = :c"), {"c": candidate_id}).mappings().first()
    if c is None:
        return None
    mentions = s.execute(text("""
        SELECT e.id AS entity_id, e.name, e.source_field, e.resolution, a.id AS article_id, a.title, a.url,
               src.name AS source, COALESCE(a.published_at, a.fetched_at) AS at
        FROM brand_candidate_mentions m JOIN article_entities e ON e.id = m.entity_id
        JOIN articles a ON a.id = m.article_id LEFT JOIN sources src ON src.id = a.source_id
        WHERE m.candidate_id = :c ORDER BY at DESC, e.id LIMIT 50
    """), {"c": candidate_id}).mappings().all()
    decisions = s.execute(text("""
        SELECT created_at, from_status, to_status, policy_version, score, reasons, actor, brand_id
        FROM brand_discovery_decisions WHERE candidate_id = :c ORDER BY created_at DESC LIMIT 50
    """), {"c": candidate_id}).mappings().all()
    enrichments = s.execute(text("""
        SELECT attribute, value, method, status, evidence, created_at FROM brand_enrichments WHERE brand_id = :b
        ORDER BY attribute, value
    """), {"b": c["brand_id"]}).mappings().all() if c["brand_id"] else []
    return _jsonable({"candidate": dict(c), "mentions": [dict(m) for m in mentions],
                      "decisions": [dict(d) for d in decisions], "enrichments": [dict(e) for e in enrichments]})


def _jsonable(value):
    if isinstance(value, dict):
        return {k: _jsonable(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_jsonable(v) for v in value]
    if isinstance(value, uuid.UUID):
        return str(value)
    if hasattr(value, "isoformat"):
        return value.isoformat()
    return value
