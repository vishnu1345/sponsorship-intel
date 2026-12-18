"""Phase 15C: full-text enrichment of stored articles from their public pages.

Bounded batches under an advisory lock (one enrichment pass at a time). For each due article: robots.txt check,
one SSRF-pinned GET (size/time limits, per-host delay), extraction (JSON-LD articleBody, else article paragraphs).
Pages that declare restricted access, have no usable body or return 401/403/404/410 are recorded as
`unavailable` (never retried); robots disallow -> `blocked`; transient failures retry with backoff up to
CONTENT_MAX_ATTEMPTS. The article's own title/summary/URL/date are never changed. A fetched text re-queues the
article's signal classification; the article-processor's content stage adds full-text entity mentions.
"""

from __future__ import annotations

import hashlib
import logging
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from sqlalchemy import text

from app.crawler.logfmt import kv

logger = logging.getLogger("app.crawler.content")

CONTENT_LOCK_KEY = 0x5349_5253_0015
PERMANENT_STATUSES = {401, 403, 404, 410, 451}


@dataclass
class ContentReport:
    status: str = "ok"
    considered: int = 0
    fetched: int = 0
    unavailable: int = 0
    blocked: int = 0
    failed: int = 0
    by_extractor: dict = field(default_factory=dict)
    duration_ms: int = 0

    def as_dict(self) -> dict:
        return dict(self.__dict__)


def _hash(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def store_page_contents(session, pages: dict, now: datetime) -> int:
    """Pages fetched during ingestion (sitemap/listing): keep their text so the article is not fetched again."""
    stored = 0
    for normalized_url, page in pages.items():
        status = "fetched" if page.text else "unavailable"
        stored += session.execute(text("""
            INSERT INTO article_contents (article_id, status, extractor, text, text_chars, content_hash, meta,
                                          attempts, fetched_at)
            SELECT a.id, :st, :ex, :tx, :n, :h, CAST(:meta AS jsonb), 1, :now FROM articles a
            WHERE a.normalized_url = :u
            ON CONFLICT (article_id) DO NOTHING
        """), {"st": status, "ex": page.extractor, "tx": page.text or None, "n": len(page.text) if page.text else None,
               "h": _hash(page.text) if page.text else None, "u": normalized_url, "now": now,
               "meta": _meta(page)}).rowcount or 0
    return stored


def _meta(page) -> str:
    import json

    return json.dumps({"json_ld_type": page.json_ld_type, "accessible": page.accessible,
                       "has_description": bool(page.description),
                       "page_published_at": page.published_at.isoformat() if page.published_at else None})


class ContentService:
    def __init__(self, session_factory, settings, *, fetcher=None, robots="auto", now=lambda: datetime.now(UTC),
                 stop=None) -> None:
        self.sessions = session_factory
        self.settings = settings
        self.fetcher = fetcher
        self.robots = robots
        self.now = now
        self.stop = stop

    def _web(self):
        if self.fetcher is None:
            from app.crawler.fetch import FeedFetcher

            self.fetcher = FeedFetcher(self.settings)
        if self.robots == "auto":
            from app.crawler.robots import RobotsPolicy

            self.robots = RobotsPolicy(self.fetcher, self.settings.rss_user_agent) \
                if self.settings.rss_respect_robots_txt else None
        return self.fetcher, self.robots

    def due(self, limit: int) -> list:
        with self.sessions() as s:
            return s.execute(text("""
                SELECT a.id, a.url FROM articles a
                JOIN sources src ON src.id = a.source_id AND src.is_active
                LEFT JOIN article_contents c ON c.article_id = a.id
                WHERE COALESCE((src.crawl_config->>'fetch_full_text')::boolean, true)
                  AND COALESCE(a.published_at, a.fetched_at) >= :since
                  AND (c.article_id IS NULL OR (c.status IN ('pending', 'failed') AND c.attempts < :max
                                                AND (c.next_attempt_at IS NULL OR c.next_attempt_at <= :now)))
                ORDER BY EXISTS (SELECT 1 FROM article_brands ab WHERE ab.article_id = a.id) DESC,
                         COALESCE(a.published_at, a.fetched_at) DESC, a.id
                LIMIT :lim
            """), {"since": self.now() - timedelta(days=self.settings.content_max_age_days),
                   "max": self.settings.content_max_attempts, "now": self.now(), "lim": limit}).all()

    def run_cycle(self, *, limit: int | None = None) -> ContentReport:
        import time

        report = ContentReport()
        started = time.monotonic()
        if not self.settings.content_fetch_enabled:
            report.status = "disabled"
            return report
        engine = self.sessions.kw["bind"]
        with engine.connect() as lock:
            if not lock.scalar(text("SELECT pg_try_advisory_lock(:k)"), {"k": CONTENT_LOCK_KEY}):
                lock.commit()
                report.status = "busy"
                return report
            lock.commit()
            try:
                for row in self.due(self.settings.content_fetch_batch if limit is None else limit):
                    if self.stop is not None and self.stop.is_set():
                        break
                    report.considered += 1
                    try:
                        self._one(row.id, row.url, report)
                    except Exception:  # isolation: one page never stops the pass
                        logger.exception(kv("content.article.crashed", article_id=row.id))
                        self._record(row.id, "failed", report, error="internal error")
            finally:
                lock.execute(text("SELECT pg_advisory_unlock(:k)"), {"k": CONTENT_LOCK_KEY})
                lock.commit()
        report.duration_ms = int((time.monotonic() - started) * 1000)
        if report.considered:
            logger.info(kv("content.cycle", **{k: v for k, v in report.as_dict().items() if k != "by_extractor"},
                           extractors=",".join(f"{k}:{v}" for k, v in report.by_extractor.items()) or None))
        return report

    def _one(self, article_id, url: str, report: ContentReport) -> None:
        from app.crawler.fetch import FetchError
        from app.crawler.pages import extract_article
        from app.crawler.service import sanitize_error

        fetcher, robots = self._web()
        if robots is not None and not robots.allowed(url):
            return self._record(article_id, "blocked", report, error="disallowed by robots.txt")
        try:
            got = fetcher.fetch(url, max_retries=1, accept="text/html,application/xhtml+xml",
                                max_bytes=self.settings.content_max_bytes)
        except FetchError as exc:
            permanent = exc.http_status in PERMANENT_STATUSES
            return self._record(article_id, "unavailable" if permanent else "failed", report,
                                http_status=exc.http_status, error=sanitize_error(exc.message, 200))
        if "html" not in (got.content_type or "").lower():
            return self._record(article_id, "unavailable", report, http_status=got.http_status,
                                error="not an HTML page")
        page = extract_article(got.content or b"", got.content_type, self.now())
        if not page.accessible:
            return self._record(article_id, "unavailable", report, http_status=got.http_status,
                                error="page declares restricted access (not stored)", page=page)
        if not page.text:
            return self._record(article_id, "unavailable", report, http_status=got.http_status,
                                error="no extractable article body", page=page)
        self._record(article_id, "fetched", report, http_status=got.http_status, page=page)

    def _record(self, article_id, status: str, report: ContentReport, *, http_status=None, error=None,
                page=None) -> None:
        setattr(report, status, getattr(report, status) + 1)
        if page is not None and page.extractor and status == "fetched":
            report.by_extractor[page.extractor] = report.by_extractor.get(page.extractor, 0) + 1
        now = self.now()
        retry = now + timedelta(seconds=self.settings.content_retry_backoff_seconds)
        body = page.text if (page is not None and status == "fetched") else None
        with self.sessions() as s, s.begin():
            s.execute(text("""
                INSERT INTO article_contents (article_id, status, extractor, text, text_chars, content_hash,
                    http_status, error, meta, attempts, next_attempt_at, fetched_at)
                VALUES (:a, :st, :ex, :tx, :n, :h, :http, :err, CAST(:meta AS jsonb), 1, :retry, :now)
                ON CONFLICT (article_id) DO UPDATE SET status = EXCLUDED.status, extractor = EXCLUDED.extractor,
                    text = EXCLUDED.text, text_chars = EXCLUDED.text_chars, content_hash = EXCLUDED.content_hash,
                    http_status = EXCLUDED.http_status, error = EXCLUDED.error, meta = EXCLUDED.meta,
                    attempts = article_contents.attempts + 1, next_attempt_at = EXCLUDED.next_attempt_at,
                    fetched_at = EXCLUDED.fetched_at, processed_at = NULL
            """), {"a": article_id, "st": status, "ex": page.extractor if page is not None else None, "tx": body,
                   "n": len(body) if body else None, "h": _hash(body) if body else None, "http": http_status,
                   "err": error, "meta": _meta(page) if page is not None else "{}", "retry": retry, "now": now})
            if status == "fetched":
                s.execute(text("UPDATE article_signals SET needs_classification = true, next_attempt_at = NULL "
                               "WHERE article_id = :a"), {"a": article_id})
