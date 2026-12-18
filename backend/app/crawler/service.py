"""Crawl orchestration: per-source lifecycle, crawl state, run history and the cycle lock.

Per source (each step its own short transaction; no transaction is held open during HTTP):
  1. begin   - insert crawl_runs(status='running'), set state.last_attempted_at; commit
  2. fetch   - conditional GET with stored validators (robots.txt checked first)
  3. parse + normalize (in memory)
  4. persist - ONE transaction: articles (ON CONFLICT DO NOTHING), run counts/status, and only
               then the new ETag/Last-Modified + last_successful_at; commit. If it fails it is
               rolled back entirely, so validators never advance past unsaved articles.
  5. on any failure - separate transaction: run -> 'failed' with a sanitized message,
               consecutive_failures + 1 (sources are never auto-disabled).
A failure in one source is contained; the cycle continues with the next source.

Phase 15C: besides RSS/Atom, `sitemap` sources (Google News / plain <urlset>) and listing pages
(`news_website`, `press_release`, `brand_website`) are crawled. Items without a usable title and listing
links are completed by fetching the article page itself (robots.txt checked, per-host delay, bounded by
`crawl_config.max_items`); only URLs not yet stored are fetched. Text extracted from those pages is kept
in `article_contents` (no second request later). HTTP 429 Retry-After pauses the source.
"""

import dataclasses
import logging
import re
import threading
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from sqlalchemy import select, text, update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

from app.crawler.config import CrawlerSettings
from app.crawler.fetch import FeedFetcher, FetchError, FetchResult
from app.crawler.logfmt import kv, safe_url
from app.crawler.normalize import ArticleCandidate, InvalidEntry, normalize_entry
from app.crawler.pages import PageParseError
from app.crawler.parse import FeedParseError, parse_feed
from app.crawler.robots import RobotsPolicy
from app.crawler.store import insert_articles
from app.models import CrawlRun, Source, SourceCrawlState

CRAWLED_TYPES = ("rss", "sitemap", "news_website", "press_release", "brand_website")
LISTING_TYPES = ("news_website", "press_release", "brand_website")  # need crawl_config.crawl_listing = true
DEFAULT_MAX_ITEMS = 30          # per crawl for sitemaps/listings (RSS keeps rss_max_entries_per_feed)
MAX_PAGE_FETCHES = 15           # article pages fetched per source per crawl (titles / listings)

logger = logging.getLogger("app.crawler")

# pg advisory lock key for "one scheduled crawl cycle at a time" (any process, any host).
CRAWLER_LOCK_KEY = 0x5349_5253_0001
MAX_FAILURE_BACKOFF = timedelta(hours=6)
_URL_IN_TEXT = re.compile(r"(https?://[^\s?#]+)[^\s]*")
_CONTROL_OR_SPACE = re.compile(r"[\x00-\x20\x7f]+")


def sanitize_error(message: str, limit: int = 500) -> str:
    """Strip query strings from any URL, control characters, and cap length."""
    cleaned = _URL_IN_TEXT.sub(r"\1", message)
    cleaned = _CONTROL_OR_SPACE.sub(" ", cleaned).strip()
    return cleaned[:limit] or "unknown error"


@dataclass(frozen=True)
class SourceRef:
    id: uuid.UUID
    name: str
    source_url: str
    priority: int
    etag: str | None
    last_modified: str | None
    last_attempted_at: datetime | None
    consecutive_failures: int
    source_type: str = "rss"
    crawl_config: dict = field(default_factory=dict)
    rate_limited_until: datetime | None = None


@dataclass
class SourceResult:
    source_id: uuid.UUID
    name: str
    status: str
    http_status: int | None = None
    entries_found: int = 0
    articles_inserted: int = 0
    duplicates_skipped: int = 0
    invalid_entries: int = 0
    error: str | None = None
    duration_ms: int = 0


@dataclass
class CycleResult:
    started_at: datetime
    finished_at: datetime | None = None
    results: list[SourceResult] = field(default_factory=list)
    not_due: int = 0
    interrupted: bool = False
    recovered_runs: int = 0


class RssCrawler:
    def __init__(
        self,
        session_factory: sessionmaker[Session],
        settings: CrawlerSettings,
        *,
        fetcher: FeedFetcher | None = None,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
        stop_event: threading.Event | None = None,
    ) -> None:
        self._sessions = session_factory
        self.settings = settings
        self._stop = stop_event or threading.Event()
        self._fetcher = fetcher or FeedFetcher(settings, sleep=self._interruptible_sleep,
                                               should_stop=self._stop.is_set)
        self._now = now

    def _interruptible_sleep(self, seconds: float) -> None:
        self._stop.wait(seconds)

    def close(self) -> None:
        self._fetcher.close()

    # --- cycle ------------------------------------------------------------------------------

    def run_cycle(self, *, force: bool = False) -> CycleResult | None:
        """Run one cycle unless another crawler holds the advisory lock (then return None)."""
        engine = self._sessions.kw["bind"]
        with engine.connect() as lock_conn:
            acquired = lock_conn.scalar(text("SELECT pg_try_advisory_lock(:k)"), {"k": CRAWLER_LOCK_KEY})
            lock_conn.commit()
            if not acquired:
                logger.warning(kv("crawl.cycle.skipped", reason="another crawl cycle holds the advisory lock"))
                return None
            try:
                return self._run_locked(force)
            finally:
                lock_conn.execute(text("SELECT pg_advisory_unlock(:k)"), {"k": CRAWLER_LOCK_KEY})
                lock_conn.commit()

    def crawl_one(self, source_id: uuid.UUID, *, force: bool = False) -> tuple[str, SourceResult | None]:
        """Crawl ONE active RSS source now, with the same lock, due-ness, robots.txt, validators
        and run history as a scheduled cycle (used by the discovery agent's fetch_rss tool).

        Returns (outcome, result): outcome is "crawled", "not_found" (no active rss source with
        that id), "not_due" (fetched too recently; no request made) or "busy" (a crawl cycle
        holds the advisory lock; no request made)."""
        engine = self._sessions.kw["bind"]
        with engine.connect() as lock_conn:
            acquired = lock_conn.scalar(text("SELECT pg_try_advisory_lock(:k)"), {"k": CRAWLER_LOCK_KEY})
            lock_conn.commit()
            if not acquired:
                return "busy", None
            try:
                src = next((s for s in self._load_sources() if s.id == source_id), None)
                if src is None:
                    return "not_found", None
                if not force and not self._is_due(src):
                    return "not_due", None
                robots = (RobotsPolicy(self._fetcher, self.settings.rss_user_agent)
                          if self.settings.rss_respect_robots_txt else None)
                return "crawled", self.crawl_source(src, robots)
            finally:
                lock_conn.execute(text("SELECT pg_advisory_unlock(:k)"), {"k": CRAWLER_LOCK_KEY})
                lock_conn.commit()

    def _run_locked(self, force: bool) -> CycleResult:
        t0 = time.monotonic()
        cycle = CycleResult(started_at=self._now())
        cycle.recovered_runs = self._recover_interrupted_runs()
        sources = self._load_sources()
        logger.info(kv("crawl.cycle.start", sources=len(sources), force=force, recovered_runs=cycle.recovered_runs))
        robots = RobotsPolicy(self._fetcher, self.settings.rss_user_agent) if self.settings.rss_respect_robots_txt else None
        for src in sources:
            if self._stop.is_set():
                cycle.interrupted = True
                logger.info(kv("crawl.cycle.interrupted", reason="shutdown requested"))
                break
            if not force and not self._is_due(src):
                cycle.not_due += 1
                logger.info(kv("crawl.source.not_due", source_id=src.id, name=src.name,
                               consecutive_failures=src.consecutive_failures))
                continue
            try:
                cycle.results.append(self.crawl_source(src, robots))
            except Exception:  # last-resort isolation: one source never stops the cycle
                logger.exception(kv("crawl.source.crashed", source_id=src.id, name=src.name))
                cycle.results.append(SourceResult(src.id, src.name, "failed", error="internal error"))
        cycle.finished_at = self._now()
        by_status: dict[str, int] = {}
        for r in cycle.results:
            by_status[r.status] = by_status.get(r.status, 0) + 1
        logger.info(kv(
            "crawl.cycle.finish", crawled=len(cycle.results), not_due=cycle.not_due,
            success=by_status.get("success", 0), not_modified=by_status.get("not_modified", 0),
            partial_failure=by_status.get("partial_failure", 0), failed=by_status.get("failed", 0),
            inserted=sum(r.articles_inserted for r in cycle.results),
            duplicates=sum(r.duplicates_skipped for r in cycle.results),
            invalid=sum(r.invalid_entries for r in cycle.results),
            duration_ms=int((time.monotonic() - t0) * 1000), interrupted=cycle.interrupted,
        ))
        return cycle

    def _recover_interrupted_runs(self) -> int:
        """Runs left 'running' by a killed worker. Safe: we hold the cycle lock."""
        with self._sessions() as s:
            res = s.execute(
                update(CrawlRun).where(CrawlRun.status == "running")
                .values(status="failed", finished_at=self._now(),
                        error_message="interrupted: crawler stopped before the run finished")
            )
            s.commit()
            return res.rowcount or 0

    def _load_sources(self) -> list[SourceRef]:
        with self._sessions() as s:
            rows = s.execute(
                select(Source, SourceCrawlState)
                .outerjoin(SourceCrawlState, SourceCrawlState.source_id == Source.id)
                .where(Source.source_type.in_(CRAWLED_TYPES), Source.is_active.is_(True))
                .order_by(Source.priority.desc(), Source.name, Source.id)
            ).all()
            return [
                SourceRef(
                    id=src.id, name=src.name, source_url=src.source_url, priority=src.priority,
                    etag=state.etag if state else None, last_modified=state.last_modified if state else None,
                    last_attempted_at=state.last_attempted_at if state else None,
                    consecutive_failures=state.consecutive_failures if state else 0,
                    source_type=src.source_type, crawl_config=dict(src.crawl_config or {}),
                    rate_limited_until=state.rate_limited_until if state else None,
                )
                for src, state in rows
                # listing pages (news / press-release / brand sites) are crawled only when opted in per source
                if src.source_type not in LISTING_TYPES or (src.crawl_config or {}).get("crawl_listing") is True
            ]

    def _is_due(self, src: SourceRef) -> bool:
        if src.rate_limited_until is not None and self._now() < src.rate_limited_until:
            return False
        if src.last_attempted_at is None:
            return True
        configured = src.crawl_config.get("min_interval_seconds")
        base = timedelta(seconds=max(self.settings.rss_min_source_interval_seconds,
                                     int(configured) if isinstance(configured, int) else 0))
        wait = min(base * (2 ** min(src.consecutive_failures, 10)), max(base, MAX_FAILURE_BACKOFF))
        return self._now() - src.last_attempted_at >= wait

    # --- one source --------------------------------------------------------------------------

    def crawl_source(self, src: SourceRef, robots: RobotsPolicy | None = None) -> SourceResult:
        t0 = time.monotonic()
        result = SourceResult(src.id, src.name, "running")
        run_id = self._begin(src)
        logger.info(kv("crawl.source.start", source_id=src.id, name=src.name, priority=src.priority,
                       url=safe_url(src.source_url), conditional=bool(src.etag or src.last_modified)))

        def finish(r: SourceResult) -> SourceResult:
            r.duration_ms = int((time.monotonic() - t0) * 1000)
            log = logger.warning if r.status == "failed" else logger.info
            log(kv("crawl.source.finish", source_id=src.id, name=src.name, status=r.status, http_status=r.http_status,
                   entries=r.entries_found, inserted=r.articles_inserted, duplicates=r.duplicates_skipped,
                   invalid=r.invalid_entries, duration_ms=r.duration_ms, error=r.error))
            return r

        if robots is not None and not robots.allowed(src.source_url):
            return finish(self._fail(run_id, result, "fetch disallowed by robots.txt for this User-Agent"))
        accept = None if src.source_type == "rss" else (
            "application/xml, text/xml;q=0.9" if src.source_type == "sitemap" else "text/html,application/xhtml+xml")
        try:
            fetched = self._fetcher.fetch(src.source_url, etag=src.etag, last_modified=src.last_modified,
                                          **({"accept": accept} if accept else {}))
        except FetchError as err:
            result.http_status = err.http_status
            return finish(self._fail(run_id, result, err.message, retry_after=err.retry_after))
        result.http_status = fetched.http_status
        if fetched.not_modified:
            return finish(self._finish_not_modified(run_id, src, result, fetched))
        pages: dict[str, object] = {}
        if src.source_type == "rss":
            try:
                parsed = parse_feed(fetched.content or b"", fetched.final_url, self.settings.rss_max_entries_per_feed,
                                    fetched.content_type)
            except FeedParseError as err:
                return finish(self._fail(run_id, result, f"malformed feed: {err}"))
            raw_entries, total = parsed.entries, parsed.total_entries
            fmt, bozo = parsed.feed_format, parsed.bozo
        else:
            try:
                raw_entries, total = self._page_entries(src, fetched, robots, pages)
            except PageParseError as err:
                return finish(self._fail(run_id, result, f"unusable {src.source_type}: {err}"))
            fmt, bozo = src.source_type, False

        fetched_at = self._now()
        candidates: list[ArticleCandidate] = []
        invalid = total - len(raw_entries) if src.source_type == "rss" else 0  # beyond the per-feed entry limit
        for entry in raw_entries:
            normalized = normalize_entry(entry, fetched.final_url, fetched_at)
            if isinstance(normalized, InvalidEntry):
                invalid += 1
                logger.debug(kv("crawl.entry.invalid", source_id=src.id, reason=normalized.reason))
            else:
                candidates.append(normalized)
        result.entries_found = total
        result.invalid_entries = invalid
        logger.info(kv("crawl.source.entries", source_id=src.id, format=fmt, found=total,
                       valid=len(candidates), invalid=invalid, bozo=bozo, pages_fetched=len(pages)))
        if total > 0 and not candidates and src.source_type == "rss":
            return finish(self._fail(run_id, result, "feed contained no usable entries"))
        return finish(self._persist(run_id, src, result, fetched, candidates, fetched_at, pages))

    # --- sitemaps and listing pages (Phase 15C) ---------------------------------------------

    def _max_items(self, src: SourceRef) -> int:
        value = src.crawl_config.get("max_items")
        return max(1, min(int(value), 200)) if isinstance(value, int) else DEFAULT_MAX_ITEMS

    def _known_urls(self, urls: list[str]) -> set[str]:
        from app.crawler.normalize import normalize_article_url

        normalized = {}
        for u in urls:
            try:
                normalized[u] = normalize_article_url(u, u)[1]
            except ValueError:
                continue
        if not normalized:
            return set()
        with self._sessions() as s:
            known = set(s.execute(text("SELECT normalized_url FROM articles WHERE normalized_url = ANY(:n)"),
                                  {"n": list(normalized.values())}).scalars())
        return {u for u, n in normalized.items() if n in known}

    def _fetch_page(self, url: str, robots: RobotsPolicy | None):
        from app.crawler.pages import extract_article

        if robots is not None and not robots.allowed(url):
            return None
        try:
            got = self._fetcher.fetch(url, max_retries=1, accept="text/html,application/xhtml+xml",
                                      max_bytes=min(self.settings.rss_max_response_bytes, 3_000_000))
        except FetchError:
            return None
        if "html" not in (got.content_type or "").lower():
            return None
        return extract_article(got.content or b"", got.content_type, self._now())

    def _page_entries(self, src: SourceRef, fetched: FetchResult, robots: RobotsPolicy | None,
                      pages: dict) -> tuple[list, int]:
        from app.crawler.pages import (
            compile_link_pattern, listing_links, page_entry, parse_sitemap, sitemap_entries,
        )

        limit = self._max_items(src)
        fetch_budget = min(MAX_PAGE_FETCHES, limit)
        if src.source_type == "sitemap":
            items, total = parse_sitemap(fetched.content or b"", self._now(), limit)
            known = self._known_urls([i.url for i in items])
            fresh = [i for i in items if i.url not in known]
            entries = []
            for item, entry in zip(fresh, sitemap_entries(fresh), strict=True):
                if not item.title or src.crawl_config.get("fetch_full_text"):
                    if fetch_budget <= 0 or self._stop.is_set():
                        if item.title:
                            entries.append(entry)
                        continue
                    fetch_budget -= 1
                    page = self._fetch_page(item.url, robots)
                    if page is not None:
                        pages[item.url] = page
                        if not item.title:
                            entry = page_entry(item.url, page)
                        elif page.description:
                            entry = dataclasses.replace(entry, summary=page.description)
                entries.append(entry)
            return entries, total
        pattern = compile_link_pattern(src.crawl_config.get("link_pattern"))
        links = listing_links(fetched.content or b"", fetched.content_type, fetched.final_url, pattern, limit)
        known = self._known_urls(links)
        entries = []
        for url in [u for u in links if u not in known][:fetch_budget]:
            if self._stop.is_set():
                break
            page = self._fetch_page(url, robots)
            if page is not None and page.title:
                pages[url] = page
                entries.append(page_entry(url, page))
        return entries, len(links)

    def _begin(self, src: SourceRef) -> uuid.UUID:
        now = self._now()
        with self._sessions() as s:
            state = s.get(SourceCrawlState, src.id)
            if state is None:
                state = SourceCrawlState(source_id=src.id, consecutive_failures=0)
                s.add(state)
            state.last_attempted_at = now
            run = CrawlRun(source_id=src.id, started_at=now, status="running")
            s.add(run)
            s.commit()
            return run.id

    def _persist(self, run_id: uuid.UUID, src: SourceRef, result: SourceResult, fetched: FetchResult,
                 candidates: list[ArticleCandidate], fetched_at: datetime, pages: dict | None = None) -> SourceResult:
        try:
            with self._sessions() as s:
                counts = insert_articles(s, src.id, candidates, fetched_at)
                result.articles_inserted = counts.inserted
                result.duplicates_skipped = counts.duplicates
                result.invalid_entries += counts.rejected
                if candidates and counts.inserted + counts.duplicates == 0:
                    s.rollback()
                    return self._fail(run_id, result, "database rejected every entry")
                result.status = "partial_failure" if result.invalid_entries else "success"
                now = self._now()
                run = s.get(CrawlRun, run_id)
                self._apply_counts(run, result, now)
                state = s.get(SourceCrawlState, src.id)
                # Validators advance in the SAME transaction as the articles they describe.
                state.etag = fetched.etag
                state.last_modified = fetched.last_modified
                state.last_successful_at = now
                state.consecutive_failures = 0
                state.last_error = None
                state.last_http_status = result.http_status
                state.rate_limited_until = None
                if pages:
                    from app.crawler.content import store_page_contents

                    store_page_contents(s, {c.normalized_url: pages.get(c.url) for c in candidates
                                            if pages.get(c.url) is not None}, now)
                s.commit()
                return result
        except SQLAlchemyError as exc:
            logger.error(kv("crawl.store.failed", source_id=src.id, error=type(exc).__name__))
            result.articles_inserted = result.duplicates_skipped = 0
            return self._fail(run_id, result, f"database error while saving articles ({type(exc).__name__})")

    def _finish_not_modified(self, run_id: uuid.UUID, src: SourceRef, result: SourceResult,
                             fetched: FetchResult) -> SourceResult:
        result.status = "not_modified"
        with self._sessions() as s:
            now = self._now()
            self._apply_counts(s.get(CrawlRun, run_id), result, now)
            state = s.get(SourceCrawlState, src.id)
            if fetched.etag:  # a 304 may carry refreshed validators for the same representation
                state.etag = fetched.etag
            if fetched.last_modified:
                state.last_modified = fetched.last_modified
            state.last_successful_at = now
            state.consecutive_failures = 0
            s.commit()
        return result

    def _fail(self, run_id: uuid.UUID, result: SourceResult, message: str,
              retry_after: float | None = None) -> SourceResult:
        result.status = "failed"
        result.error = sanitize_error(message)
        try:
            with self._sessions() as s:
                run = s.get(CrawlRun, run_id)
                self._apply_counts(run, result, self._now())
                run.error_message = result.error
                state = s.get(SourceCrawlState, result.source_id)
                if state is not None:
                    state.consecutive_failures += 1
                    state.last_error = result.error
                    state.last_http_status = result.http_status
                    if result.http_status == 429 or retry_after:
                        wait = min(float(retry_after or self.settings.rss_min_source_interval_seconds),
                                   float(self.settings.rss_max_retry_after_seconds) * 12)
                        state.rate_limited_until = self._now() + timedelta(seconds=wait)
                s.commit()
        except SQLAlchemyError as exc:  # recorded as 'interrupted' by the next cycle's recovery
            logger.error(kv("crawl.run.record_failed", source_id=result.source_id, error=type(exc).__name__))
        return result

    @staticmethod
    def _apply_counts(run: CrawlRun, result: SourceResult, now: datetime) -> None:
        run.status = result.status
        run.finished_at = now
        run.http_status = result.http_status
        run.entries_found = result.entries_found
        run.articles_inserted = result.articles_inserted
        run.duplicates_skipped = result.duplicates_skipped
        run.invalid_entries = result.invalid_entries
