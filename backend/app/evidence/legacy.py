"""Backward-compatible bridge: mirror the existing news pipeline into the unified evidence model (MS1).

  articles          -> evidence_records     every processed article (title + summary + extracted full text when present),
                                            idempotent on article_id; the article stays the source of truth
  article_signals   -> sponsorship_signals  classified (article, brand) pairs whose type maps into the taxonomy
                                            (LEGACY_TYPE_MAP) and whose brand role is responsible for the activity;
                                            brand identity is the existing pipeline's link (`legacy_article_brand_link`)
  duplicate links   -> origin_evidence_id   Phase 6 duplicate links mark syndicated copies as non-independent

READ-ONLY with respect to the legacy tables: articles, article_signals, events, leads, scoring, CRM, pitches, feedback and
notifications are never written. Mirrored signals are `not_evaluated` for creators and nothing reads them for matching.
Weekly topic bucket (`w:<ISO week>` of the best-known date) keeps one signal per brand/type/week; articles about the
same thing in the same week corroborate each other only when they are independent (see corroboration.py).
The signal cursor lives in pipeline_state `evidence_mirror`; running again after a crash or a full re-run changes nothing.
"""

from __future__ import annotations

import json
import logging
import uuid
from dataclasses import dataclass, field
from datetime import datetime

from sqlalchemy import select, text
from sqlalchemy.orm import Session, sessionmaker

from app.evidence.adapters.news import article_to_draft
from app.evidence.config import EvidenceSettings, get_evidence_settings
from app.evidence.service import EvidenceLink, SignalDraft, ingest_evidence, record_signal
from app.evidence.taxonomy import LEGACY_TYPE_MAP
from app.models import Article, ArticleContent, ArticleSignal, Brand, EvidenceRecord, Source

logger = logging.getLogger("app.evidence.legacy")
STATE_KEY = "evidence_mirror"
MIRRORED_ROLES = ("primary", "co_primary", "partner")


@dataclass
class MirrorReport:
    articles_mirrored: int = 0
    duplicates_linked: int = 0
    signals_mirrored: int = 0
    signals_skipped: dict[str, int] = field(default_factory=dict)
    errors: int = 0

    def skip(self, reason: str) -> None:
        self.signals_skipped[reason] = self.signals_skipped.get(reason, 0) + 1

    def as_dict(self) -> dict:
        return {"articles_mirrored": self.articles_mirrored, "duplicates_linked": self.duplicates_linked,
                "signals_mirrored": self.signals_mirrored, "signals_skipped": dict(self.signals_skipped),
                "errors": self.errors}


def week_topic(when: datetime) -> str:
    iso = when.isocalendar()
    return f"w:{iso.year}-{iso.week:02d}"


def _mirror_one(s: Session, article_id: uuid.UUID, settings: EvidenceSettings, report: MirrorReport) -> str | None:
    article = s.get(Article, article_id)
    source = s.get(Source, article.source_id)
    content = s.scalar(select(ArticleContent.text).where(ArticleContent.article_id == article_id,
                                                          ArticleContent.status == "fetched"))
    try:
        with s.begin_nested():
            res = ingest_evidence(s, article_to_draft(article, source_name=source.name if source else None,
                                                      source_type=source.source_type if source else None,
                                                      content_text=content, migrated=True), settings=settings)
        return res.outcome
    except Exception as exc:
        report.errors += 1
        logger.warning("evidence.mirror.article_failed article=%s error=%s", article_id, type(exc).__name__)
        return None


def mirror_articles(s: Session, *, limit: int, settings: EvidenceSettings, report: MirrorReport) -> int:
    rows = s.execute(text("""
        SELECT a.id FROM articles a LEFT JOIN evidence_records e ON e.article_id = a.id
        WHERE e.id IS NULL AND a.processing_status = 'completed'
        ORDER BY a.fetched_at, a.id LIMIT :n"""), {"n": limit}).scalars().all()
    for article_id in rows:
        if _mirror_one(s, article_id, settings, report) == "created":
            report.articles_mirrored += 1
    return len(rows)


def link_duplicates(s: Session, report: MirrorReport) -> None:
    """Phase 6 duplicate links -> origin pointers (earliest evidence of the pair becomes the origin). Idempotent."""
    res = s.execute(text("""
        UPDATE evidence_records c SET origin_evidence_id = COALESCE(o.origin_evidence_id, o.id)
        FROM article_duplicate_links l
        JOIN evidence_records o ON o.article_id = l.related_article_id
        WHERE c.article_id = l.article_id AND c.origin_evidence_id IS NULL AND c.id <> o.id
          AND COALESCE(o.origin_evidence_id, o.id) <> c.id"""))
    report.duplicates_linked += res.rowcount or 0


def mirror_signals(s: Session, *, limit: int, settings: EvidenceSettings, report: MirrorReport) -> int:
    state = s.execute(text("SELECT value FROM pipeline_state WHERE key = :k"), {"k": STATE_KEY}).scalar() or {}
    cursor_at = state.get("classified_at")
    cursor_id = state.get("id")
    q = select(ArticleSignal).where(ArticleSignal.classified_at.is_not(None)).order_by(
        ArticleSignal.classified_at, ArticleSignal.id).limit(limit)
    if cursor_at:
        q = q.where((ArticleSignal.classified_at > datetime.fromisoformat(cursor_at)) |
                    ((ArticleSignal.classified_at == datetime.fromisoformat(cursor_at)) &
                     (ArticleSignal.id > uuid.UUID(cursor_id))))
    rows = s.scalars(q).all()
    last = None
    for asig in rows:
        last = asig
        mapped = LEGACY_TYPE_MAP.get(asig.signal_type or "")
        if asig.signal_type is None or asig.strength == "none":
            report.skip("no_signal")
            continue
        if mapped is None:
            report.skip("type_not_mirrored")
            continue
        if asig.brand_role not in MIRRORED_ROLES:
            report.skip("brand_role_not_responsible")
            continue
        ev = s.scalar(select(EvidenceRecord).where(EvidenceRecord.article_id == asig.article_id))
        brand = s.get(Brand, asig.brand_id)
        if ev is None and _mirror_one(s, asig.article_id, settings, report) == "created":
            report.articles_mirrored += 1
            ev = s.scalar(select(EvidenceRecord).where(EvidenceRecord.article_id == asig.article_id))
        if ev is None:
            report.skip("article_not_mirrored")  # counted, never silent; `python -m app.evidence reset-cursor` re-scans
            continue
        if brand is None or not brand.is_active or brand.merged_into_id is not None:
            report.skip("brand_inactive_or_merged")
            continue
        when = ev.published_at or ev.observed_at
        try:
            with s.begin_nested():
                record_signal(s, SignalDraft(
                    signal_type=mapped, subject_name=brand.name, brand_id=brand.id,
                    identity_basis=("legacy_article_brand_link",), topic_key=week_topic(when),
                    effective_at=asig.event_date, expires_at=asig.expires_at,
                    reasons=(f"legacy:{asig.signal_type}", f"legacy_strength:{asig.strength}", f"legacy_role:{asig.brand_role}",
                             f"legacy_method:{asig.method}"),
                    evidence=[EvidenceLink(ev.id, "primary" if asig.strength == "strong" else "supporting", asig.quote)]),
                    settings=settings)
            report.signals_mirrored += 1
        except Exception as exc:
            report.errors += 1
            logger.warning("evidence.mirror.signal_failed article_signal=%s error=%s", asig.id, type(exc).__name__)
    if last is not None:
        s.execute(text("""INSERT INTO pipeline_state (key, value, updated_at) VALUES (:k, CAST(:v AS jsonb), now())
                          ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, updated_at = now()"""),
                  {"k": STATE_KEY, "v": json.dumps({"classified_at": last.classified_at.isoformat(), "id": str(last.id)})})
    return len(rows)


class EvidenceMirror:
    """One bounded mirror cycle; used by the article-processor after the signal stage and by the CLI."""

    def __init__(self, sessions: sessionmaker[Session], settings: EvidenceSettings | None = None) -> None:
        self.sessions = sessions
        self.settings = settings or get_evidence_settings()

    def run_cycle(self, *, max_batches: int = 1) -> MirrorReport:
        report = MirrorReport()
        if not self.settings.evidence_mirror_enabled:
            return report
        for _ in range(max_batches):
            with self.sessions() as s, s.begin():
                n = mirror_articles(s, limit=self.settings.evidence_mirror_batch, settings=self.settings, report=report)
                link_duplicates(s, report)
            with self.sessions() as s, s.begin():
                m = mirror_signals(s, limit=self.settings.evidence_mirror_batch, settings=self.settings, report=report)
            if n == 0 and m == 0:
                break
        return report
