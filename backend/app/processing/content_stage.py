"""Phase 15C: entity mentions from extracted article text (article_contents), then incremental relinking.

Runs in the article-processor (it holds the NER model) after each processing cycle, before brand discovery, so
brands named only in the body become candidates (15A) and linked brands get article_brands rows, events and
signal classification (15B). Bounded per cycle; each article in its own short transaction under the processing
lock; idempotent (the unique mention constraint) and restart-safe (processed_at is set in the same transaction).
"""

from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass, field

from sqlalchemy import text

from app.crawler.logfmt import kv
from app.processing.entities import BrandLexicon
from app.processing.linking import RelinkResult, _relink_article

logger = logging.getLogger("app.processing.content")

MAX_CONTENT_CHARS = 6000  # lead of the article: where the responsible brand and activity are described


@dataclass
class ContentStageReport:
    articles: int = 0
    mentions: int = 0
    links_added: int = 0
    events_created: int = 0
    events_joined: int = 0
    remaining: int = 0
    errors: list = field(default_factory=list)

    def as_dict(self) -> dict:
        return dict(self.__dict__)


def process_contents(session_factory, extractor, *, limit: int = 25, event_window_hours: float = 72,
                     stop=None) -> ContentStageReport:
    from app.processing.service import PROCESSING_LOCK_KEY

    report = ContentStageReport()
    with session_factory() as s:
        ids = s.execute(text("""SELECT article_id FROM article_contents WHERE status = 'fetched' AND processed_at IS NULL
                                ORDER BY fetched_at, article_id LIMIT :n"""), {"n": limit + 1}).scalars().all()
        lexicon = BrandLexicon.load(s)
    report.remaining = max(0, len(ids) - limit)
    if not ids:
        return report
    matcher = lexicon.phrase_matcher(extractor.nlp)
    relink = RelinkResult()
    for article_id in ids[:limit]:
        if stop is not None and stop.is_set():
            break
        try:
            with session_factory() as s, s.begin():
                s.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": PROCESSING_LOCK_KEY})
                row = s.execute(text("""SELECT c.text FROM article_contents c JOIN articles a ON a.id = c.article_id
                                        WHERE c.article_id = :a AND c.status = 'fetched' AND c.processed_at IS NULL
                                        FOR UPDATE OF c SKIP LOCKED"""), {"a": article_id}).first()
                if row is None:
                    continue
                entities = extractor.extract_fields((("content", row.text[:MAX_CONTENT_CHARS]),), lexicon, matcher)
                keep = []
                for e in entities:
                    res = e.resolution
                    keep.append(s.execute(text("""
                        INSERT INTO article_entities (id, article_id, name, normalized_name, entity_type, spacy_label,
                            source_field, start_offset, end_offset, extraction_method, resolution, brand_id,
                            candidate_brand_ids)
                        VALUES (:id, :a, :name, :norm, :type, :label, 'content', :start, :end, :method, :res, :brand,
                                CAST(:cands AS uuid[]))
                        ON CONFLICT ON CONSTRAINT uq_article_entities_mention DO UPDATE
                        SET name = EXCLUDED.name, normalized_name = EXCLUDED.normalized_name,
                            resolution = EXCLUDED.resolution, brand_id = EXCLUDED.brand_id,
                            candidate_brand_ids = EXCLUDED.candidate_brand_ids
                        RETURNING id
                    """), {"id": uuid.uuid4(), "a": article_id, "name": e.name, "norm": e.normalized_name,
                           "type": e.entity_type, "label": e.spacy_label, "start": e.start_offset, "end": e.end_offset,
                           "method": e.extraction_method, "res": res.resolution, "brand": res.brand_id,
                           "cands": [str(b) for b in res.candidate_brand_ids] if res.candidate_brand_ids else None}
                    ).scalar_one())
                s.execute(text("""DELETE FROM article_entities WHERE article_id = :a AND source_field = 'content'
                                  AND NOT (id = ANY(CAST(:keep AS uuid[])))"""),
                          {"a": article_id, "keep": [str(k) for k in keep]})
                _relink_article(s, article_id, lexicon, relink, event_window_hours)
                s.execute(text("UPDATE article_contents SET processed_at = now() WHERE article_id = :a"),
                          {"a": article_id})
                s.execute(text("UPDATE article_signals SET needs_classification = true WHERE article_id = :a"),
                          {"a": article_id})
                report.articles += 1
                report.mentions += len(entities)
        except Exception as exc:  # isolation: one article never stops the stage
            logger.exception(kv("content_stage.article.failed", article_id=article_id))
            report.errors.append(type(exc).__name__)
    report.links_added, report.events_created, report.events_joined = (
        relink.links_added, relink.events_created, relink.events_joined)
    if report.articles or report.errors:
        logger.info(kv("content_stage.cycle", **{k: v for k, v in report.as_dict().items() if k != "errors"},
                       errors=len(report.errors)))
    return report
