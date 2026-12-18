"""SearXNG-compatible JSON search (`GET {base}/search?q=...&format=json`).

Point SEARXNG_BASE_URL only at an instance you operate or are explicitly permitted to use, with
the JSON format enabled. Public instances are rate-limited and often block automated clients;
nothing here retries around blocks, solves CAPTCHAs or rotates identities. The base URL is
operator configuration, not model input. Phase 15C: the Compose profile `search` runs a private instance
(no published port); when its upstream engines are blocked or unresponsive and return nothing, this raises
SearchError (reported as such), it never pretends an empty result is a real "no results"."""

from __future__ import annotations

from datetime import UTC, datetime
from urllib.parse import urlsplit

import httpx

from app.agents.search.base import SearchError, SearchResult


class SearxngSearchProvider:
    name = "searxng"

    def __init__(self, base_url: str, *, timeout: float = 15, client: httpx.Client | None = None) -> None:
        self.base_url = base_url.rstrip("/")
        self._client = client or httpx.Client(timeout=timeout, trust_env=False, follow_redirects=False)
        self.last_unresponsive: list[str] = []

    def health(self) -> dict:
        """Instance liveness (GET /healthz on the private instance); does not query upstream engines."""
        try:
            ok = self._client.get(f"{self.base_url}/healthz").status_code == 200
        except httpx.HTTPError:
            ok = False
        return {"provider": self.name, "status": "up" if ok else "down",
                "unresponsive_engines": self.last_unresponsive}

    def close(self) -> None:
        self._client.close()

    def search(self, query: str, k: int) -> list[SearchResult]:
        try:
            resp = self._client.get(f"{self.base_url}/search",
                                    params={"q": query, "format": "json", "safesearch": 1})
        except httpx.HTTPError as exc:
            raise SearchError(f"search request failed ({type(exc).__name__})", transient=True) from None
        if resp.status_code == 429:
            raise SearchError("search provider rate limit (HTTP 429); not retried")
        if resp.status_code >= 500:
            raise SearchError(f"search provider returned HTTP {resp.status_code}", transient=True)
        if resp.status_code != 200:
            raise SearchError(f"search provider returned HTTP {resp.status_code}")
        try:
            body = resp.json()
            items = body.get("results") or []
        except (ValueError, AttributeError):
            raise SearchError("search provider returned non-JSON (is format=json enabled?)") from None
        unresponsive = [str(e[0])[:40] for e in (body.get("unresponsive_engines") or []) if isinstance(e, list | tuple) and e]
        self.last_unresponsive = unresponsive
        if not items and unresponsive:
            raise SearchError("no results: upstream engines unresponsive or blocked ("
                              + ", ".join(sorted(set(unresponsive))[:6]) + ")")
        results = []
        for item in items:
            url = str(item.get("url") or "")
            parts = urlsplit(url)
            if parts.scheme not in ("http", "https") or not parts.hostname:
                continue
            published = None
            raw_date = item.get("publishedDate")
            if isinstance(raw_date, str):
                try:
                    published = datetime.fromisoformat(raw_date.replace("Z", "+00:00"))
                    published = published if published.tzinfo else published.replace(tzinfo=UTC)
                except ValueError:
                    published = None
            results.append(SearchResult(title=str(item.get("title") or "")[:300], url=url,
                                        snippet=str(item.get("content") or "")[:500], domain=parts.hostname,
                                        published_at=published))
            if len(results) >= k:
                break
        return results
