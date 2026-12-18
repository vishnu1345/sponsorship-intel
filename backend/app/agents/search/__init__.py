"""Replaceable web search providers. Results are discovery LEADS, never verification.

Providers register a factory in PROVIDERS (name -> factory(settings)); only free, self-hosted or explicitly
configured providers are built. A paid provider could be added the same way, but none is connected (Phase 15C
keeps the platform at zero additional service cost). `build_search_provider` wraps the provider with bounded
retries for transient failures, a minimum interval between queries and, when a session factory is given, a
PostgreSQL result cache (`inference_cache`, task `web_search`)."""

from collections.abc import Callable

from app.agents.search.base import (
    CachedSearchProvider,
    DisabledSearchProvider,
    MockSearchProvider,
    ResilientSearchProvider,
    SearchError,
    SearchProvider,
    SearchResult,
    SearchUnavailable,
    clean_query,
)

__all__ = ["CachedSearchProvider", "DisabledSearchProvider", "MockSearchProvider", "PROVIDERS",
           "ResilientSearchProvider", "SearchError", "SearchProvider", "SearchResult", "SearchUnavailable",
           "build_search_provider", "clean_query", "provider_health"]


def _searxng(settings) -> SearchProvider:
    from app.agents.search.searxng import SearxngSearchProvider

    if not settings.searxng_base_url:
        raise ValueError("SEARCH_PROVIDER=searxng requires SEARXNG_BASE_URL")
    return SearxngSearchProvider(settings.searxng_base_url, timeout=settings.search_timeout_seconds)


PROVIDERS: dict[str, Callable[[object], SearchProvider]] = {
    "disabled": lambda settings: DisabledSearchProvider(),
    "searxng": _searxng,
}


def build_search_provider(settings, *, sessions=None) -> SearchProvider:
    name = settings.search_provider
    if name not in PROVIDERS:
        raise ValueError(f"SEARCH_PROVIDER={name!r} cannot be built from settings (mock is test-only)")
    provider = PROVIDERS[name](settings)
    if name == "disabled":
        return provider
    provider = ResilientSearchProvider(provider, max_attempts=getattr(settings, "search_max_attempts", 2),
                                       min_interval=getattr(settings, "search_min_interval_seconds", 1.0))
    if sessions is not None:
        provider = CachedSearchProvider(provider, sessions, ttl_hours=getattr(settings, "search_cache_ttl_hours", 24))
    return provider


def provider_health(provider: SearchProvider) -> dict:
    """Cheap status for admin views: never runs a query."""
    check = getattr(provider, "health", None)
    return check() if check else {"provider": provider.name, "status": "unknown"}
