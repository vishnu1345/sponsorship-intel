"""Bounded research workflows. Each returns a WorkflowResult; none writes brands, events or leads directly.

Shared pattern ("search -> safe fetch -> verify -> ingest"): queries are built ONLY from public names (brand names,
category labels, generic marketing words), never from creator data. A search result is a lead, not evidence: a
page is ingested only after an SSRF-safe, robots-respecting fetch (the crawler's pinned fetcher), a parse as
untrusted data, a publication date within the evidence window and, for brand-focused tasks, the brand's name in
the page. Ingested pages become ordinary articles, so 15A brand discovery and 15B signals/eligibility decide what
they mean. IDs come only from the task row (validated against the database), never from search output.

Exceptions are classified: Transient (provider/network; retried with backoff) vs. everything else (failed).
"""

from __future__ import annotations

import logging
import re
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.crawler.logfmt import kv
from app.normalization import canonical_domain, normalize_name, normalize_url

logger = logging.getLogger("app.research")

NON_ARTICLE_HOSTS = frozenset({
    "instagram.com", "facebook.com", "x.com", "twitter.com", "youtube.com", "linkedin.com", "reddit.com",
    "pinterest.com", "threads.net", "tiktok.com", "quora.com", "wikipedia.org", "amazon.in", "amazon.com",
    "flipkart.com", "play.google.com", "apps.apple.com", "modash.io", "feedspot.com",
})
SIGNAL_WORDS = {
    "influencer_campaign": "influencer campaign", "public_creator_recruitment": "creators programme",
    "brand_ambassador": "brand ambassador", "sponsorship": "sponsorship", "product_launch": "launch",
    "marketing_campaign": "campaign", "seasonal_promotion": "campaign", "partnership": "partnership",
}


class Transient(Exception):
    """Provider or network failure worth retrying later."""


class SearchMissing(Exception):
    """No search provider configured: the task is skipped, not failed."""


@dataclass
class Budget:
    searches: int
    fetches: int


@dataclass
class WorkflowResult:
    status: str  # succeeded | no_finding | skipped
    summary: str
    data: dict = field(default_factory=dict)


@dataclass
class Context:
    sessions: object
    settings: object
    search: object | None          # SearchProvider or None (disabled)
    fetcher: object
    robots: object
    now: datetime
    budget: Budget
    stop: object | None = None
    trace: list = field(default_factory=list)  # bounded tool-usage trace (no page text, no reasoning)

    def note(self, tool: str, **fields) -> None:
        if len(self.trace) < 40:
            self.trace.append({"tool": tool, **{k: v for k, v in fields.items() if v is not None}})


# ------------------------------------------------------------------------------------------- primitives
def _search(ctx: Context, query: str) -> list:
    from app.agents.search import SearchError, SearchUnavailable

    if ctx.search is None:
        raise SearchMissing()
    if ctx.budget.searches <= 0:
        ctx.note("search", query=query[:120], outcome="budget_exhausted")
        return []
    ctx.budget.searches -= 1
    try:
        results = ctx.search.search(query, ctx.settings.research_results_per_search)
    except SearchUnavailable as exc:
        raise SearchMissing() from exc
    except SearchError as exc:
        ctx.note("search", query=query[:120], outcome="error", transient=exc.transient)
        if exc.transient or "unresponsive" in str(exc):
            raise Transient(f"search: {str(exc)[:120]}") from exc
        return []
    ctx.note("search", query=query[:120], results=len(results))
    return results


def _candidate_urls(results, seen: set[str]) -> list[tuple[str, str]]:
    out = []
    for r in results:
        try:
            norm = normalize_url(r.url)
            domain = canonical_domain(norm)
        except ValueError:
            continue
        if not r.url.lower().startswith("https://") or norm in seen:
            continue
        if domain in NON_ARTICLE_HOSTS or any(domain.endswith("." + h) for h in NON_ARTICLE_HOSTS):
            continue
        from urllib.parse import urlsplit

        path = urlsplit(norm).path.strip("/")
        if path.count("/") < 1 and len(path) < 25:  # homepages / section fronts are not articles
            continue
        seen.add(norm)
        out.append((r.url, norm))
    return out


def _fetch_page(ctx: Context, url: str):
    """ArticlePage or None. Network failures on a single page are not task failures (isolation)."""
    from app.crawler.fetch import FetchError
    from app.crawler.pages import PageParseError, extract_article

    if ctx.budget.fetches <= 0:
        return None, "budget_exhausted"
    if ctx.robots is not None and not ctx.robots.allowed(url):
        ctx.note("fetch", domain=_domain(url), outcome="robots_disallowed")
        return None, "robots_disallowed"
    ctx.budget.fetches -= 1
    try:
        fetched = ctx.fetcher.fetch(url, max_bytes=ctx.settings.research_max_page_bytes, max_retries=1,
                                    accept="text/html,application/xhtml+xml;q=0.9")
    except FetchError as exc:
        if str(exc).startswith("unsafe destination"):  # refused by the SSRF guard (private IP, bad scheme...)
            ctx.note("fetch", domain=_domain(url), outcome="refused")
            return None, "unsafe_url"
        ctx.note("fetch", domain=_domain(url), outcome="error", http_status=exc.http_status)
        return None, f"fetch_error:{exc.http_status or 'network'}"
    except ValueError:
        ctx.note("fetch", domain=_domain(url), outcome="refused")
        return None, "unsafe_url"
    try:
        page = extract_article(fetched.content or b"", fetched.content_type, ctx.now)
    except PageParseError:
        ctx.note("fetch", domain=_domain(url), outcome="unparseable")
        return None, "unparseable"
    ctx.note("fetch", domain=_domain(url), outcome="ok", extractor=page.extractor,
             text_chars=len(page.text or ""))
    return (page, fetched.final_url or url), None


def _domain(url: str) -> str | None:
    try:
        return canonical_domain(normalize_url(url))
    except ValueError:
        return None


def _mentions(page, name: str) -> bool:
    from app.brand_discovery.rules import identity_base

    hay = f" {normalize_name(' '.join([page.title or '', page.description or '', (page.text or '')[:8000]]))} "
    needles = {normalize_name(name), identity_base(normalize_name(name))}
    return any(n and len(n) >= 3 and f" {n} " in hay for n in needles)


def search_and_ingest(ctx: Context, queries: list[str], *, require_name: str | None = None) -> dict:
    """Run queries, fetch the best new article candidates, ingest the verified ones."""
    from app.research.ingest import ingest_page

    seen: set[str] = set()
    stats = {"queries": 0, "results": 0, "fetched": 0, "ingested": 0, "already_known": 0, "rejected": {}}
    ingested: list[str] = []
    max_age = timedelta(days=ctx.settings.research_max_page_age_days)

    def reject(reason: str) -> None:
        stats["rejected"][reason] = stats["rejected"].get(reason, 0) + 1

    for q in queries:
        if ctx.stop is not None and ctx.stop.is_set():
            break
        results = _search(ctx, q)
        stats["queries"] += 1
        stats["results"] += len(results)
        for url, norm in _candidate_urls(results, seen):
            with ctx.sessions() as s:
                known = s.execute(text("SELECT id FROM articles WHERE normalized_url = :u"), {"u": norm}).scalar()
            if known:
                stats["already_known"] += 1
                continue
            got, why = _fetch_page(ctx, url)
            if got is None:
                reject(why)
                if why == "budget_exhausted":
                    break
                continue
            page, final_url = got
            stats["fetched"] += 1
            if not page.title:
                reject("no_title")
                continue
            if page.published_at is None:
                reject("no_publication_date")
                continue
            if ctx.now - page.published_at > max_age or page.published_at > ctx.now + timedelta(days=1):
                reject("outside_evidence_window")
                continue
            if require_name and not _mentions(page, require_name):
                reject("brand_not_mentioned")
                continue
            with ctx.sessions() as s, s.begin():
                article_id, created = ingest_page(s, final_url, page, ctx.now)
            if created and article_id:
                stats["ingested"] += 1
                ingested.append(str(article_id))
            else:
                stats["already_known"] += 1
    stats["article_ids"] = ingested[:20]
    return stats


def _result(stats: dict, what: str) -> WorkflowResult:
    if stats.get("ingested"):
        return WorkflowResult("succeeded", f"ingested {stats['ingested']} new article(s) {what}", stats)
    return WorkflowResult("no_finding", f"no new verifiable evidence {what}", stats)


# ------------------------------------------------------------------------------------------- workflows
def _task_brand(s: Session, task) -> tuple[uuid.UUID, str]:
    row = s.execute(text("SELECT id, name, is_active, merged_into_id FROM brands WHERE id = :b"),
                    {"b": task.brand_id}).first()
    if row is None:
        raise LookupError("brand no longer exists")
    if not row.is_active:
        raise LookupError("brand is inactive" + (" (merged)" if row.merged_into_id else ""))
    return row.id, row.name


def event_investigation(ctx: Context, task) -> WorkflowResult:
    with ctx.sessions() as s:
        _, name = _task_brand(s, task)
        ev = s.execute(text("SELECT status, signal_type FROM events WHERE id = :e"), {"e": task.event_id}).first()
    if ev is None:
        return WorkflowResult("skipped", "event no longer exists")
    if ev.status != "candidate":
        return WorkflowResult("skipped", f"event already {ev.status}")
    words = SIGNAL_WORDS.get(ev.signal_type or "", "campaign")
    stats = search_and_ingest(ctx, [f'"{name}" {words}', f'"{name}" brand news'], require_name=name)
    return _result(stats, f"for {name}")


def opportunity_validation(ctx: Context, task) -> WorkflowResult:
    with ctx.sessions() as s:
        _, name = _task_brand(s, task)
        ev = s.execute(text("SELECT status, signal_type FROM events WHERE id = :e"), {"e": task.event_id}).first()
    if ev is None or ev.status != "accepted":
        return WorkflowResult("skipped", "opportunity no longer accepted")
    words = SIGNAL_WORDS.get(ev.signal_type or "", "campaign")
    stats = search_and_ingest(ctx, [f'"{name}" {words}'], require_name=name)
    return _result(stats, f"newer than the current evidence for {name}")


def niche_discovery(ctx: Context, task) -> WorkflowResult:
    label = str(task.params.get("label") or task.params.get("category") or "")[:60]
    if not label:
        return WorkflowResult("skipped", "no category")
    keywords = [str(k)[:30] for k in (task.params.get("keywords") or [])][:1]  # k-anonymous aggregate only
    second = f"{label} {keywords[0]} brand campaign" if keywords else f"{label} brand launches campaign"
    stats = search_and_ingest(ctx, [f"{label} brand influencer campaign India", second])
    return _result(stats, f"for {label} creators")


def brand_discovery(ctx: Context, task) -> WorkflowResult:
    query = str(task.params.get("query") or "")[:160]
    if not query:
        return WorkflowResult("skipped", "no query")
    return _result(search_and_ingest(ctx, [query]), "from global discovery")


def brand_enrichment(ctx: Context, task) -> WorkflowResult:
    """Official website (15A verifier: search lead + homepage check), then description and, only when the brand
    has no industry at all, an industry inferred from the verified homepage text. Website/description are
    'verified' (seen on the official site); industry stays 'inferred'."""
    from app.brand_discovery import enrich
    from app.brand_discovery.website import verify_website
    from app.models import Brand, BrandTaxonomyTerm
    from app.registry_service import RegistryConflict, ensure_no_brand_conflict, set_brand_website
    from sqlalchemy import select

    if ctx.search is None:
        raise SearchMissing()
    with ctx.sessions() as s:
        brand_id, name = _task_brand(s, task)
        has_site = s.execute(text("SELECT website IS NOT NULL FROM brands WHERE id = :b"), {"b": brand_id}).scalar()
    changes: dict = {}
    if has_site:
        return WorkflowResult("skipped", "website already known", {"brand": name})
    if ctx.budget.searches <= 0:
        return WorkflowResult("no_finding", "search budget exhausted")
    ctx.budget.searches -= 1
    result = verify_website(name, ctx.search, ctx.fetcher, ctx.robots, max_bytes=ctx.settings.research_max_page_bytes)
    ctx.note("verify_website", outcome=result.status)
    if result.status == "unavailable":
        raise SearchMissing()
    if result.status == "failed" and (result.evidence or {}).get("stage") == "search":
        raise Transient("search failed during website verification")
    if result.status != "verified":
        return WorkflowResult("no_finding", f"official website not verified ({result.status})",
                              {"verification": result.status, "evidence": result.evidence})
    ev = result.evidence or {}
    with ctx.sessions() as s, s.begin():
        brand = s.get(Brand, brand_id, with_for_update=True)
        if brand is None or brand.website:
            return WorkflowResult("skipped", "brand changed meanwhile")
        previous = brand.canonical_domain
        set_brand_website(brand, result.website)
        try:
            ensure_no_brand_conflict(s, brand)
        except RegistryConflict:
            set_brand_website(brand, None)
            brand.canonical_domain = previous
            return WorkflowResult("no_finding", "verified domain belongs to another brand (identity conflict)",
                                  {"domain": ev.get("domain"), "conflict": True})
        if brand.verification_state == "provisional":
            brand.verification_state = "website_verified"
        changes["website"] = result.website
        _enrichment(s, brand.id, "website", result.website, "website", "verified", ev)
        desc = (ev.get("description") or "").strip()
        if desc and not brand.description:
            brand.description = desc[:500]
            changes["description"] = True
            _enrichment(s, brand.id, "description", desc[:500], "website", "verified", {"domain": ev.get("domain")})
        industries = [t for t in brand.terms if t.classification_type == "industry"]
        if not industries:
            inf, detail = enrich.infer_industry(name, [ev.get("page_title") or "", desc])
            if inf is not None:
                term = s.execute(select(BrandTaxonomyTerm).where(BrandTaxonomyTerm.classification_type == "industry",
                                                                BrandTaxonomyTerm.key == inf.value,
                                                                BrandTaxonomyTerm.is_active)).scalar_one_or_none()
                if term is not None:
                    brand.terms.append(term)
                    changes["industry"] = inf.value
                    _enrichment(s, brand.id, "industry", inf.value, "website", "inferred",
                                {"source": "official_homepage", **(inf.evidence or {})})
    s_text = ", ".join(f"{k}" for k in changes) or "nothing new"
    return WorkflowResult("succeeded", f"verified official website for {name}; updated {s_text}",
                          {"brand": name, "changes": changes, "domain": ev.get("domain")})


def _enrichment(s: Session, brand_id, attribute: str, value: str, method: str, status: str, evidence: dict) -> None:
    import json

    s.execute(text("""
        INSERT INTO brand_enrichments (id, brand_id, attribute, value, method, status, evidence, policy_version)
        VALUES (gen_random_uuid(), :b, :a, :v, :m, :st, CAST(:ev AS jsonb), 'research-1')
        ON CONFLICT ON CONSTRAINT uq_brand_enrichments_value DO NOTHING
    """), {"b": brand_id, "a": attribute, "v": value[:500], "m": method, "st": status,
           "ev": json.dumps(evidence, default=str)})


def identity_resolution(ctx: Context, task) -> WorkflowResult:
    """Re-check a suspected duplicate pair; merge automatically only on the strict rule (same verified official
    domain + name/alias containment). Otherwise try to verify missing websites (new evidence), then re-check;
    unresolved pairs stay for an administrator (listed in the duplicates view)."""
    from app.identity import find_conflicts, merge_brands, preferred_target

    try:
        a, b = uuid.UUID(str(task.params["brand_a"])), uuid.UUID(str(task.params["brand_b"]))
    except (KeyError, ValueError):
        return WorkflowResult("skipped", "invalid brand pair")

    def current():
        with ctx.sessions() as s:
            return next((c for c in find_conflicts(s, limit=500) if {c.brand_a, c.brand_b} == {a, b}), None)

    conflict = current()
    if conflict is None:
        return WorkflowResult("skipped", "no longer a suspected duplicate")
    if not conflict.auto_mergeable and ctx.search is not None:
        for bid in (a, b):
            sub = type("T", (), {"brand_id": bid, "params": {}})()
            try:
                brand_enrichment(ctx, sub)
            except (LookupError, SearchMissing):
                continue
        conflict = current()
        if conflict is None:
            return WorkflowResult("skipped", "no longer a suspected duplicate")
    if not conflict.auto_mergeable:
        return WorkflowResult("no_finding", "insufficient evidence to merge (left for review)",
                              {"basis": list(conflict.basis), "names": list(conflict.names)})
    with ctx.sessions() as s, s.begin():
        source, target = preferred_target(s, a, b)
        merge_brands(s, source, target, method="auto_domain", actor="research",
                     evidence={"basis": list(conflict.basis), "domain": conflict.domain})
    ctx.note("merge", basis=",".join(conflict.basis))
    return WorkflowResult("succeeded", "merged duplicate brands (same verified domain)",
                          {"source": str(source), "target": str(target), "basis": list(conflict.basis)})


_FEED_LINK = re.compile(r"""<link\b[^>]*\btype=["']application/(?:rss|atom)\+xml["'][^>]*>""", re.IGNORECASE)
_HREF = re.compile(r"""\bhref=["']([^"']{1,500})["']""", re.IGNORECASE)


def source_discovery(ctx: Context, task) -> WorkflowResult:
    """Look for a supported ingestion method on a publisher research keeps landing on: an advertised RSS/Atom feed
    (homepage <link rel=alternate>) or a news sitemap declared in robots.txt. Records a PROPOSAL on the inactive
    source; an administrator activates it (terms/quality are a human decision)."""
    import json
    from urllib.parse import urljoin

    from app.crawler.fetch import FetchError

    try:
        source_id = uuid.UUID(str(task.params["source_id"]))
    except (KeyError, ValueError):
        return WorkflowResult("skipped", "invalid source")
    with ctx.sessions() as s:
        row = s.execute(text("SELECT homepage_url, is_active, origin FROM sources WHERE id = :s"),
                        {"s": source_id}).first()
    if row is None or row.is_active or row.origin != "research":
        return WorkflowResult("skipped", "source not a research proposal")
    domain = _domain(row.homepage_url)
    proposal: dict = {}
    home = f"https://{domain}/"
    if ctx.robots is None or ctx.robots.allowed(home):
        try:
            fetched = ctx.fetcher.fetch(home, max_bytes=1_500_000, max_retries=1, accept="text/html")
            html = (fetched.content or b"")[:1_500_000].decode("utf-8", "replace")
            for tag in _FEED_LINK.findall(html)[:3]:
                m = _HREF.search(tag)
                if m:
                    url = urljoin(home, m.group(1))
                    if url.startswith("https://") and _domain(url) == domain:
                        proposal = {"source_type": "rss", "url": url}
                        break
        except (FetchError, ValueError):
            pass
    if not proposal:
        try:
            robots = ctx.fetcher.fetch(f"https://{domain}/robots.txt", max_bytes=200_000, max_retries=1,
                                       accept="text/plain")
            for line in (robots.content or b"").decode("utf-8", "replace").splitlines():
                if line.lower().startswith("sitemap:") and "news" in line.lower():
                    url = line.split(":", 1)[1].strip()
                    if url.startswith("https://") and _domain(url) == domain:
                        proposal = {"source_type": "sitemap", "url": url}
                        break
        except (FetchError, ValueError):
            pass
    ctx.note("source_discovery", domain=domain, outcome=proposal.get("source_type", "none"))
    with ctx.sessions() as s, s.begin():
        s.execute(text("""UPDATE sources SET crawl_config = crawl_config || CAST(:c AS jsonb), updated_at = now()
                          WHERE id = :s"""),
                  {"s": source_id, "c": json.dumps({"proposal_checked_at": ctx.now.isoformat(),
                                                    **({"proposed_ingestion": proposal} if proposal else {})})})
    if proposal:
        return WorkflowResult("succeeded", f"found a {proposal['source_type']} for {domain} (awaiting admin)",
                              {"domain": domain, "proposal": proposal})
    return WorkflowResult("no_finding", f"no advertised feed or news sitemap for {domain}", {"domain": domain})


WORKFLOWS = {
    "event_investigation": event_investigation, "opportunity_validation": opportunity_validation,
    "niche_discovery": niche_discovery, "brand_discovery": brand_discovery, "brand_enrichment": brand_enrichment,
    "identity_resolution": identity_resolution, "source_discovery": source_discovery,
}


def run_workflow(ctx: Context, task) -> WorkflowResult:
    fn = WORKFLOWS.get(task.kind)
    if fn is None:
        return WorkflowResult("skipped", f"unknown task kind {task.kind}")
    started = datetime.now(UTC)
    result = fn(ctx, task)
    logger.info(kv("research.workflow", kind=task.kind, status=result.status,
                   seconds=round((datetime.now(UTC) - started).total_seconds(), 1)))
    return result
