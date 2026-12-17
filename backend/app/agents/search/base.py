from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol


class SearchError(Exception):
    """The provider failed (network, HTTP, malformed response)."""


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


class DisabledSearchProvider:
    name = "disabled"

    def search(self, query: str, k: int) -> list[SearchResult]:
        raise SearchUnavailable("live web search is disabled (SEARCH_PROVIDER=disabled); use stored articles, "
                                "registered sources and the brand/event tools instead")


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
