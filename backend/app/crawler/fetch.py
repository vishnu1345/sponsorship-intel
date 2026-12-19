"""HTTP fetching for feeds: bounded retries with exponential backoff, 429/Retry-After,
conditional requests (ETag / Last-Modified), manual redirect handling with per-hop SSRF
checks, response size and time limits, per-host politeness delay."""

import logging
import random
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from urllib.parse import urljoin, urlsplit

import httpx

from app.crawler.config import CrawlerSettings
from app.crawler.logfmt import kv, safe_url
from app.crawler.netsafe import (
    DnsResolutionError,
    PinnedTransport,
    Resolver,
    UnsafeDestination,
    check_url_policy,
    resolve_public_addresses,
)

logger = logging.getLogger("app.crawler.fetch")

FEED_ACCEPT = "application/rss+xml, application/atom+xml, application/xml;q=0.9, text/xml;q=0.9, */*;q=0.1"
REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})
TRANSIENT_STATUSES = frozenset({408, 500, 502, 503, 504})
MAX_BACKOFF_SECONDS = 60.0


@dataclass
class FetchResult:
    not_modified: bool
    http_status: int
    final_url: str
    content: bytes | None = None
    etag: str | None = None
    last_modified: str | None = None
    content_type: str | None = None
    attempts: int = 1


class FetchError(Exception):
    """A fetch that did not produce a usable response. `transient` errors may be retried."""

    def __init__(self, message: str, *, http_status: int | None = None, transient: bool = False,
                 retry_after: float | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.http_status = http_status
        self.transient = transient
        self.retry_after = retry_after
        self.attempts = 1


def parse_retry_after(value: str | None, now: datetime | None = None) -> float | None:
    """Retry-After as delta-seconds or HTTP-date -> seconds (>= 0); None if absent/invalid."""
    if not value:
        return None
    value = value.strip()
    if value.isdigit():
        return float(value)
    try:
        when = parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=UTC)
    return max(0.0, (when - (now or datetime.now(UTC))).total_seconds())


def build_client(settings: CrawlerSettings, resolver: Resolver = resolve_public_addresses) -> httpx.Client:
    return httpx.Client(
        transport=PinnedTransport(resolver),
        timeout=httpx.Timeout(connect=settings.rss_connect_timeout_seconds, read=settings.rss_request_timeout_seconds,
                              write=settings.rss_request_timeout_seconds, pool=settings.rss_connect_timeout_seconds),
        follow_redirects=False,  # redirects are followed manually so every hop is checked
        trust_env=False,
        headers={"User-Agent": settings.rss_user_agent},
    )


class FeedFetcher:
    def __init__(
        self,
        settings: CrawlerSettings,
        *,
        client: httpx.Client | None = None,
        resolver: Resolver = resolve_public_addresses,
        sleep: Callable[[float], object] = time.sleep,
        monotonic: Callable[[], float] = time.monotonic,
        should_stop: Callable[[], bool] = lambda: False,
        rng: Callable[[], float] = random.random,
    ) -> None:
        self.settings = settings
        self._resolver = resolver
        self._client = client or build_client(settings, resolver)
        self._owns_client = client is None
        self._sleep = sleep
        self._monotonic = monotonic
        self._should_stop = should_stop
        self._rng = rng
        self._last_request: dict[str, float] = {}
        self._host_delay: dict[str, float] = {}

    def close(self) -> None:
        if self._owns_client:
            self._client.close()

    def set_host_delay(self, host: str, seconds: float) -> None:
        """Raise the politeness delay for a host (e.g. robots.txt Crawl-delay, capped)."""
        self._host_delay[host] = min(max(seconds, self.settings.rss_per_host_delay_seconds), 60.0)

    # --- public ---------------------------------------------------------------------------

    def fetch(self, url: str, *, etag: str | None = None, last_modified: str | None = None,
              max_bytes: int | None = None, max_retries: int | None = None,
              accept: str = FEED_ACCEPT, before_request: Callable[[str], None] | None = None) -> FetchResult:
        headers = {"Accept": accept}
        if etag:
            headers["If-None-Match"] = etag
        if last_modified:
            headers["If-Modified-Since"] = last_modified
        limit = max_bytes or self.settings.rss_max_response_bytes
        retries = self.settings.rss_max_retries if max_retries is None else max_retries
        attempt = 0
        while True:
            attempt += 1
            try:
                result = self._attempt(url, headers, limit, before_request)
                result.attempts = attempt
                return result
            except FetchError as err:
                err.attempts = attempt
                if not err.transient or attempt > retries:
                    if err.transient:
                        err.message = f"{err.message} (gave up after {attempt} attempts)"
                    raise
                delay = self._retry_delay(err, attempt)
                logger.warning(kv("crawl.http.retry", url=safe_url(url), attempt=attempt, max_retries=retries,
                                  reason=err.message, delay_s=delay))
                self._sleep(delay)
                if self._should_stop():
                    raise FetchError("crawler is shutting down", transient=True) from None

    # --- internals ------------------------------------------------------------------------

    def _retry_delay(self, err: FetchError, attempt: int) -> float:
        base = self.settings.rss_retry_backoff_seconds
        if err.retry_after is not None:
            if err.retry_after > self.settings.rss_max_retry_after_seconds:
                raise FetchError(
                    f"{err.message}; Retry-After {int(err.retry_after)}s exceeds the "
                    f"{self.settings.rss_max_retry_after_seconds}s limit, deferring to a later cycle",
                    http_status=err.http_status, transient=False,
                ) from None
            return max(err.retry_after, base)
        delay = base * (2 ** (attempt - 1)) * (1 + 0.25 * self._rng())
        return min(delay, MAX_BACKOFF_SECONDS)

    def _wait_for_host(self, host: str) -> None:
        delay = self._host_delay.get(host, self.settings.rss_per_host_delay_seconds)
        last = self._last_request.get(host)
        if last is not None and delay > 0:
            remaining = delay - (self._monotonic() - last)
            if remaining > 0:
                self._sleep(remaining)
        self._last_request[host] = self._monotonic()

    def _check_destination(self, url: str) -> None:
        try:
            host, port = check_url_policy(url)
            self._resolver(host, port)
        except UnsafeDestination as exc:
            raise FetchError(f"unsafe destination: {exc}") from None
        except DnsResolutionError as exc:
            raise FetchError(str(exc), transient=True) from None

    def _attempt(self, url: str, headers: dict[str, str], limit: int, before_request) -> FetchResult:
        current = url
        for _hop in range(self.settings.rss_max_redirects + 1):
            self._check_destination(current)
            if before_request is not None:
                before_request(current)
            host = urlsplit(current).hostname or ""
            self._wait_for_host(host)
            started = self._monotonic()
            try:
                with self._client.stream("GET", current, headers=headers) as resp:
                    status = resp.status_code
                    elapsed_ms = int((self._monotonic() - started) * 1000)
                    if status in REDIRECT_STATUSES:
                        location = resp.headers.get("location")
                        if not location:
                            raise FetchError(f"HTTP {status} redirect without Location", http_status=status)
                        target = urljoin(current, location.strip())
                        if urlsplit(current).scheme == "https" and urlsplit(target).scheme == "http":
                            raise FetchError("refused redirect from https to http", http_status=status)
                        logger.info(kv("crawl.http.redirect", status=status, url=safe_url(current),
                                       location=safe_url(target)))
                        current = target
                        continue
                    if status == 304:
                        logger.info(kv("crawl.http.not_modified", url=safe_url(current), ms=elapsed_ms))
                        return FetchResult(not_modified=True, http_status=304, final_url=current,
                                           etag=resp.headers.get("etag"), last_modified=resp.headers.get("last-modified"))
                    if status == 200:
                        body = self._read_limited(resp, limit, started)
                        logger.info(kv("crawl.http.ok", status=200, url=safe_url(current), bytes=len(body),
                                       ms=int((self._monotonic() - started) * 1000)))
                        return FetchResult(not_modified=False, http_status=200, final_url=current, content=body,
                                           etag=resp.headers.get("etag"), last_modified=resp.headers.get("last-modified"),
                                           content_type=resp.headers.get("content-type"))
                    logger.warning(kv("crawl.http.error", status=status, url=safe_url(current), ms=elapsed_ms))
                    reason = f"HTTP {status} {resp.reason_phrase}".strip()
                    if status == 429:
                        raise FetchError(reason, http_status=status, transient=True,
                                         retry_after=parse_retry_after(resp.headers.get("retry-after")))
                    if status in TRANSIENT_STATUSES:
                        raise FetchError(reason, http_status=status, transient=True,
                                         retry_after=parse_retry_after(resp.headers.get("retry-after")))
                    # Other 4xx (401/403/404/410/...) and unexpected statuses: permanent for this run.
                    raise FetchError(reason, http_status=status)
            except UnsafeDestination as exc:  # raised by the pinned backend at connect time
                raise FetchError(f"unsafe destination: {exc}") from None
            except httpx.TimeoutException as exc:
                raise FetchError(f"timeout ({type(exc).__name__})", transient=True) from None
            except httpx.DecodingError:
                raise FetchError("malformed response encoding") from None
            except httpx.TransportError as exc:
                if "CERTIFICATE_VERIFY_FAILED" in str(exc) or "certificate" in str(exc).lower():
                    raise FetchError("TLS certificate verification failed") from None
                raise FetchError(f"network error ({type(exc).__name__})", transient=True) from None
        raise FetchError(f"too many redirects (more than {self.settings.rss_max_redirects})")

    def _read_limited(self, resp: httpx.Response, limit: int, started: float) -> bytes:
        declared = resp.headers.get("content-length")
        if declared and declared.isdigit() and int(declared) > limit:
            raise FetchError(f"response too large (Content-Length {declared} > {limit} bytes)", http_status=200)
        deadline = started + self.settings.total_request_seconds
        chunks: list[bytes] = []
        total = 0
        for chunk in resp.iter_bytes():  # decoded (gzip etc.): the limit applies to decompressed size
            total += len(chunk)
            if total > limit:
                raise FetchError(f"response too large (more than {limit} bytes)", http_status=200)
            if self._monotonic() > deadline:
                raise FetchError("timeout (response body too slow)", http_status=200, transient=True)
            chunks.append(chunk)
        return b"".join(chunks)
