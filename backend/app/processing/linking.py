"""Incremental brand (re)linking from STORED mentions (Phase 15A): no spaCy, no crawl, no re-embedding.

When the registry changes (brand registered/activated/deactivated, alias added) the mentions already in
`article_entities` are re-resolved with the same `BrandLexicon` the processor uses (same normalizer and case policy),
and `article_brands` is rewritten for the affected articles exactly as `ArticleProcessor._persist` would: first linked
mention per brand (title before summary, by offset) is the evidence. New links get event-candidate grouping with the
article's vector of the ACTIVE embedding version (skipped, and reported, when the article has none yet: it is grouped
when it is next processed).

Work selection per run:
  * always: unresolved mentions whose normalized name is a registry form, and links to inactive brands;
  * when the registry fingerprint (hash of all active names/aliases) differs from the last completed run: every linked
    or ambiguous mention too (their brand set may have changed).
Each article is rewritten in its own short transaction under the processing advisory lock, so it never interleaves
with a processor persist. Re-running is a no-op (only differing rows are written; links are upserted). The fingerprint
is stored only after a run that covered all selected articles, so an interrupted run is simply resumed.
"""

from __future__ import annotations

import hashlib
import logging
import uuid
from collections import defaultdict
from dataclasses import dataclass, field

from sqlalchemy import text
from sqlalchemy.orm import Session, sessionmaker

from app.crawler.logfmt import kv
from app.processing.entities import BrandLexicon, Resolution

logger = logging.getLogger("app.processing.linking")
STATE_KEY = "brand_relink"
_ORDER = "(e.source_field <> 'title'), e.start_offset NULLS LAST, e.end_offset, e.extraction_method, e.entity_type, e.id"


@dataclass
class RelinkResult:
    full_scan: bool = False
    checked_mentions: int = 0
    articles_changed: int = 0
    mentions_updated: int = 0
    links_added: int = 0
    links_removed: int = 0
    events_created: int = 0
    events_joined: int = 0
    events_skipped_no_vector: int = 0
    remaining_articles: int = 0
    linked_brand_ids: set = field(default_factory=set)

    def as_dict(self) -> dict:
        d = {k: v for k, v in self.__dict__.items() if k != "linked_brand_ids"}
        d["brands_newly_linked"] = len(self.linked_brand_ids)
        return d


def lexicon_fingerprint(lexicon: BrandLexicon) -> str:
    rows = sorted(f"{f.brand_id}|{f.kind}|{f.text}" for f in lexicon.forms)
    return hashlib.sha256("\n".join(rows).encode()).hexdigest()


def _differs(res: Resolution, resolution: str, brand_id, candidates) -> bool:
    want_cands = sorted(str(c) for c in res.candidate_brand_ids) if res.candidate_brand_ids else None
    have_cands = sorted(str(c) for c in candidates) if candidates else None
    return (res.resolution, res.brand_id, want_cands) != (resolution, brand_id, have_cands)


def relink(session_factory: sessionmaker[Session], *, max_articles: int = 200, event_window_hours: float = 72,
           stop=None) -> RelinkResult:
    from app.processing.service import PROCESSING_LOCK_KEY

    result = RelinkResult()
    with session_factory() as session:
        lexicon = BrandLexicon.load(session)
        fingerprint = lexicon_fingerprint(lexicon)
        state = session.execute(text("SELECT value FROM pipeline_state WHERE key = :k"), {"k": STATE_KEY}).scalar()
        result.full_scan = (state or {}).get("fingerprint") != fingerprint
        forms = sorted({f.normalized for f in lexicon.forms if f.normalized})
        rows = session.execute(text("""
            SELECT e.id, e.article_id, e.name, e.resolution, e.brand_id, e.candidate_brand_ids
            FROM article_entities e
            LEFT JOIN brands b ON b.id = e.brand_id
            WHERE (e.resolution = 'unresolved' AND e.normalized_name = ANY(CAST(:forms AS text[])))
               OR (e.resolution = 'linked' AND NOT b.is_active)
               OR (:full AND e.resolution <> 'unresolved')
        """), {"forms": forms, "full": result.full_scan}).all()
    result.checked_mentions = len(rows)
    dirty: list[uuid.UUID] = []
    for row in rows:
        if _differs(lexicon.resolve(row.name), row.resolution, row.brand_id, row.candidate_brand_ids):
            if row.article_id not in dirty:
                dirty.append(row.article_id)
    todo, result.remaining_articles = dirty[:max_articles], max(0, len(dirty) - max_articles)
    for article_id in todo:
        if stop is not None and stop.is_set():
            result.remaining_articles += 1
            continue
        with session_factory() as session, session.begin():
            session.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": PROCESSING_LOCK_KEY})
            _relink_article(session, article_id, lexicon, result, event_window_hours)
    if result.remaining_articles == 0 and not (stop is not None and stop.is_set()):
        with session_factory() as session, session.begin():
            session.execute(text("""
                INSERT INTO pipeline_state (key, value, updated_at) VALUES (:k, CAST(:v AS jsonb), now())
                ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, updated_at = now()
            """), {"k": STATE_KEY, "v": f'{{"fingerprint": "{fingerprint}"}}'})
    if result.articles_changed or result.full_scan:
        logger.info(kv("relink.finish", **result.as_dict()))
    return result


def _relink_article(session: Session, article_id: uuid.UUID, lexicon: BrandLexicon, result: RelinkResult,
                    window_hours: float) -> None:
    entities = session.execute(text(f"""
        SELECT e.id, e.name, e.resolution, e.brand_id, e.candidate_brand_ids FROM article_entities e
        WHERE e.article_id = :a ORDER BY {_ORDER} FOR UPDATE
    """), {"a": article_id}).all()
    links: dict[uuid.UUID, tuple[str, uuid.UUID]] = {}
    changed = 0
    for e in entities:
        res = lexicon.resolve(e.name)
        if _differs(res, e.resolution, e.brand_id, e.candidate_brand_ids):
            session.execute(text("""
                UPDATE article_entities SET resolution = :r, brand_id = :b, candidate_brand_ids = CAST(:c AS uuid[])
                WHERE id = :id
            """), {"r": res.resolution, "b": res.brand_id, "id": e.id,
                   "c": [str(c) for c in res.candidate_brand_ids] if res.candidate_brand_ids else None})
            changed += 1
        if res.resolution == "linked" and res.brand_id not in links:
            links[res.brand_id] = (res.link_method, e.id)
    existing = {r.brand_id for r in session.execute(
        text("SELECT brand_id FROM article_brands WHERE article_id = :a"), {"a": article_id})}
    for brand_id, (method, evidence_id) in links.items():
        session.execute(text("""
            INSERT INTO article_brands (id, article_id, brand_id, link_method, evidence_entity_id)
            VALUES (:id, :a, :b, :m, :ev)
            ON CONFLICT ON CONSTRAINT uq_article_brands_article_brand DO UPDATE
            SET link_method = EXCLUDED.link_method, evidence_entity_id = EXCLUDED.evidence_entity_id
        """), {"id": uuid.uuid4(), "a": article_id, "b": brand_id, "m": method, "ev": evidence_id})
    removed = session.execute(text(
        "DELETE FROM article_brands WHERE article_id = :a AND NOT (brand_id = ANY(CAST(:keep AS uuid[])))"),
        {"a": article_id, "keep": [str(b) for b in links]}).rowcount or 0
    new = [b for b in links if b not in existing]
    result.mentions_updated += changed
    result.links_added += len(new)
    result.links_removed += removed
    result.linked_brand_ids.update(new)
    if changed or new or removed:
        result.articles_changed += 1
    if new:
        _assign_events(session, article_id, new, result, window_hours)


def _assign_events(session: Session, article_id: uuid.UUID, brand_ids: list[uuid.UUID], result: RelinkResult,
                   window_hours: float) -> None:
    from app.processing.events import assign_event

    row = session.execute(text("""
        SELECT ae.embedding::text AS vec, v.model_name, v.model_revision, v.event_similarity_threshold,
               COALESCE(a.published_at, a.fetched_at) AS eff
        FROM articles a
        JOIN embedding_versions v ON v.status = 'active'
        JOIN article_embeddings ae ON ae.article_id = a.id AND ae.embedding_version_id = v.id
        WHERE a.id = :a
    """), {"a": article_id}).first()
    if row is None or row.event_similarity_threshold is None:
        result.events_skipped_no_vector += len(brand_ids)
        return
    for brand_id in brand_ids:
        action = assign_event(session, article_id=article_id, brand_id=brand_id, effective_at=row.eff, vector=row.vec,
                              model_name=row.model_name, model_revision=row.model_revision, window_hours=window_hours,
                              threshold=row.event_similarity_threshold)
        if action is not None and action.action == "created":
            result.events_created += 1
        elif action is not None and action.action == "joined":
            result.events_joined += 1


def pending_counts(session: Session) -> dict:
    """Cheap observability numbers for admin views."""
    by = defaultdict(int)
    for res, n in session.execute(text("SELECT resolution, count(*) FROM article_entities GROUP BY 1")):
        by[res] = n
    return dict(by)
