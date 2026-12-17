"""Replaceable web search providers. Results are discovery LEADS, never verification."""

from app.agents.search.base import (
    DisabledSearchProvider,
    MockSearchProvider,
    SearchError,
    SearchProvider,
    SearchResult,
    SearchUnavailable,
)

__all__ = ["DisabledSearchProvider", "MockSearchProvider", "SearchError", "SearchProvider", "SearchResult",
           "SearchUnavailable", "build_search_provider"]


def build_search_provider(settings) -> SearchProvider:
    if settings.search_provider == "disabled":
        return DisabledSearchProvider()
    if settings.search_provider == "searxng":
        from app.agents.search.searxng import SearxngSearchProvider

        if not settings.searxng_base_url:
            raise ValueError("SEARCH_PROVIDER=searxng requires SEARXNG_BASE_URL")
        return SearxngSearchProvider(settings.searxng_base_url, timeout=settings.search_timeout_seconds)
    raise ValueError(f"SEARCH_PROVIDER={settings.search_provider!r} cannot be built from settings (mock is test-only)")
