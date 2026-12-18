from __future__ import annotations

import hashlib
import json
import re
import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from typing import Protocol

MAX_QUERY_CHARS = 200
_CONTROL = re.compile(r"[\x00-\x1f\x7f]+")


class SearchError(Exception):
    """The provider failed (network, HTTP, malformed response, upstream engines blocked)."""

    def __init__(self, message: str, *, transient: bool = False) -> None:
        super().__init__(message)
        self.transient = transient


class SearchUnavailable(SearchError):
    """Live web search is not configured: the agent must rely on stored data."""


@dataclass(frozen=True)
class SearchResult:
    title: str
    url: str
    snippet: str
    domain: str
    published_at: datetime | None = None  # only when the provider reports it reliably


class SearchProvider(Protocol):
    name: str

    def search(self, query: str, k: int) -> list[SearchResult]: ...


def clean_query(query: str) -> str:
    """Bounded, single-line query text (queries are built by code from public names, never from creator data)."""
    return " ".join(_CONTROL.sub(" ", query or "").split())[:MAX_QUERY_CHARS]


class DisabledSearchProvider:
    name = "disabled"

    def search(self, query: str, k: int) -> list[SearchResult]:
        raise SearchUnavailable("live web search is disabled (SEARCH_PROVIDER=disabled); use stored articles, "
                                "registered sources and the brand/event tools instead")

    def health(self) -> dict:
        return {"provider": self.name, "status": "disabled"}


class MockSearchProvider:
    """Deterministic results for tests: a fixed list, or a function of the query."""

    name = "mock"

    def __init__(self, results: Sequence[SearchResult] | Callable[[str], Sequence[SearchResult]] | Exception = ()):
        self._results = results
        self.queries: list[str] = []

    def search(self, query: str, k: int) -> list[SearchResult]:
        self.queries.append(query)
        if isinstance(self._results, Exception):
            raise self._results
        results = self._results(query) if callable(self._results) else self._results
        return list(results)[:k]


class ResilientSearchProvider:
    """Bounded retries for TRANSIENT failures only (timeouts, connection errors, HTTP 5xx), with backoff, and a
    minimum interval between queries from this process. Rate limits (HTTP 429) and blocks are never retried
    around. Records the last outcome for health views."""

    def __init__(self, inner: SearchProvider, *, max_attempts: int = 2, min_interval: float = 1.0,
                 backoff: float = 1.0, sleep: Callable[[float], None] = time.sleep,
                 monotonic: Callable[[], float] = time.monotonic) -> None:
        self.inner = inner
        self.name = inner.name
        self.max_attempts = max(1, max_attempts)
        self.min_interval = max(0.0, min_interval)
        self.backoff = backoff
        self.sleep = sleep
        self.monotonic = monotonic
        self._last_call = None
        self._lock = threading.Lock()
        self.last_status: dict = {"status": "unused"}
        from app.providers import gate

        self.gate = gate("search")  # Phase 15D circuit breaker (shared per process)

    def search(self, query: str, k: int) -> list[SearchResult]:
        query = clean_query(query)
        if not query:
            raise SearchError("empty query")
        k = max(1, min(int(k), 20))
        if not self.gate.allow():
            raise SearchError("search provider is cooling down after repeated failures", transient=False)
        for attempt in range(1, self.max_attempts + 1):
            with self._lock:
                if self._last_call is not None:
                    wait = self.min_interval - (self.monotonic() - self._last_call)
                    if wait > 0:
                        self.sleep(wait)
                self._last_call = self.monotonic()
            try:
                results = self.inner.search(query, k)
            except SearchUnavailable:
                raise
            except SearchError as exc:
                self.last_status = {"status": "error", "error": str(exc)[:200], "at": datetime.now(UTC).isoformat()}
                if exc.transient and attempt < self.max_attempts:
                    self.sleep(self.backoff * attempt)
                    continue
                from app.providers import is_provider_failure

                if is_provider_failure(exc):
                    self.gate.failure(str(exc))
                raise
            self.last_status = {"status": "ok", "results": len(results), "at": datetime.now(UTC).isoformat()}
            self.gate.success()
            return results
        raise SearchError("search failed")  # pragma: no cover (loop always returns or raises)

    def health(self) -> dict:
        inner = getattr(self.inner, "health", None)
        return {"provider": self.name, **(inner() if inner else {}), "last": self.last_status}

    def close(self) -> None:
        close = getattr(self.inner, "close", None)
        if close:
            close()


class CachedSearchProvider:
    """Caches successful result lists in PostgreSQL (`inference_cache`, task `web_search`) for `ttl_hours`, so
    the same query from several tasks or workers is sent upstream once. Errors are never cached."""

    TASK = "web_search"

    def __init__(self, inner: SearchProvider, sessions, *, ttl_hours: float = 24,
                 now: Callable[[], datetime] = lambda: datetime.now(UTC)) -> None:
        self.inner = inner
        self.name = inner.name
        self.sessions = sessions
        self.ttl = timedelta(hours=ttl_hours)
        self.now = now
        self.hits = self.misses = 0
        self.gate = getattr(inner, "gate", None)

    def _key(self, query: str, k: int) -> str:
        return "search:" + hashlib.sha256(f"{self.name}|{k}|{clean_query(query).lower()}".encode()).hexdigest()

    def search(self, query: str, k: int) -> list[SearchResult]:
        from sqlalchemy import text

        key = self._key(query, k)
        with self.sessions() as s:
            row = s.execute(text("SELECT result, created_at FROM inference_cache WHERE cache_key = :k"),
                            {"k": key}).first()
        if row is not None and row.created_at >= self.now() - self.ttl:
            self.hits += 1
            return [SearchResult(**{**r, "published_at": datetime.fromisoformat(r["published_at"])
                                    if r.get("published_at") else None}) for r in row.result.get("results", [])]
        self.misses += 1
        results = self.inner.search(query, k)
        payload = {"results": [{**asdict(r), "published_at": r.published_at.isoformat() if r.published_at else None}
                               for r in results]}
        with self.sessions() as s, s.begin():
            s.execute(text("""
                INSERT INTO inference_cache (cache_key, task, model, result, created_at)
                VALUES (:k, :t, :m, CAST(:r AS jsonb), :now)
                ON CONFLICT (cache_key) DO UPDATE SET result = EXCLUDED.result, created_at = EXCLUDED.created_at
            """), {"k": key, "t": self.TASK, "m": self.name, "r": json.dumps(payload), "now": self.now()})
        return results

    def health(self) -> dict:
        inner = getattr(self.inner, "health", None)
        return {**(inner() if inner else {"provider": self.name}), "cache_hits": self.hits, "cache_misses": self.misses}

    def close(self) -> None:
        close = getattr(self.inner, "close", None)
        if close:
            close()
