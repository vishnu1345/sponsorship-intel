"""Official-website verification (Phase 15A), separate from identity verification.

Never invents or probes domains: candidate sites come ONLY from search results (leads), and a site is accepted only
when (1) its registrable first label equals the compacted brand name and (2) one SSRF-safe, robots-respecting GET of
its homepage (the crawler's pinned fetcher: HTTPS, public IPs, size/time limits) shows the brand name in the page
title/description/heading text. Fetched HTML is parsed as untrusted data, never rendered or executed.
Statuses: unavailable (no search provider), not_found, failed (provider/fetch error), verified.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime

from app.brand_discovery.rules import compact, identity_base
from app.normalization import canonical_domain, normalize_name, normalize_url


@dataclass(frozen=True)
class WebsiteResult:
    status: str
    website: str | None = None
    evidence: dict | None = None


def _label_matches(domain: str, name: str) -> bool:
    label = domain.split(".")[0].replace("-", "")
    keys = {compact(name), compact(identity_base(normalize_name(name)))}
    return bool(label) and label in {k for k in keys if len(k) >= 3}


def verify_website(name: str, search, fetcher, robots, *, max_bytes: int, k: int = 5) -> WebsiteResult:
    from app.agents.search import SearchError, SearchUnavailable
    from app.agents.web import HTML_TYPES, decode, extract
    from app.crawler.fetch import FetchError

    try:
        results = search.search(f"{name} official website", k)
    except SearchUnavailable:
        return WebsiteResult("unavailable")
    except SearchError as exc:
        return WebsiteResult("failed", evidence={"stage": "search", "error": type(exc).__name__})
    seen: set[str] = set()
    for r in results:
        try:
            domain = canonical_domain(normalize_url(r.url))
        except ValueError:
            continue
        if domain in seen or not _label_matches(domain, name):
            continue
        seen.add(domain)
        homepage = f"https://{domain}/"
        if robots is not None and not robots.allowed(homepage):
            continue
        try:
            fetched = fetcher.fetch(homepage, max_bytes=max_bytes, max_retries=1,
                                    accept="text/html,application/xhtml+xml;q=0.9")
        except FetchError as exc:
            return WebsiteResult("failed", evidence={"stage": "fetch", "domain": domain, "http_status": exc.http_status})
        content_type = (fetched.content_type or "").split(";")[0].strip().lower()
        if content_type not in HTML_TYPES:
            continue
        page = extract(decode(fetched.content or b"", fetched.content_type), datetime.now(UTC))
        haystack = f" {normalize_name(page.title + ' ' + page.description + ' ' + page.text[:3000])} "
        if f" {identity_base(normalize_name(name))} " in haystack:
            try:
                final_domain = canonical_domain(normalize_url(fetched.final_url))
            except ValueError:
                continue
            if final_domain != domain and not final_domain.endswith("." + domain) \
                    and not _label_matches(final_domain, name):
                continue  # redirected to an unrelated site
            return WebsiteResult("verified", website=normalize_url(f"https://{final_domain}/"), evidence={
                "search_result_url": r.url[:300], "domain": final_domain, "page_title": page.title[:200],
                "description": page.description[:300], "checked_at": datetime.now(UTC).isoformat()})
    return WebsiteResult("not_found", evidence={"checked_domains": sorted(seen)[:5]})
