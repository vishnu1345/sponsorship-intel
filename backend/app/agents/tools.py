"""The discovery agent's tools: the ONLY capabilities the model has.

Each tool has a Pydantic input schema (unknown fields rejected), a budget class and a handler
that runs application code with fixed, parameterized queries. There is deliberately no SQL,
shell, filesystem, admin-API or arbitrary-HTTP tool:
- fetch_rss only crawls an ACTIVE registered RSS source, through the existing crawler (cycle
  lock, due-ness, robots.txt, conditional GET, SSRF pinning, run history);
- fetch_webpage only fetches URLs that a tool returned earlier in the same run (search results,
  stored articles, brand websites), through the crawler's SSRF-pinned fetcher, honouring
  robots.txt, with no cookies, no JavaScript and no retry around 401/402/403;
- creator data is exposed only as aggregated category counts with small counts suppressed.
"""

from __future__ import annotations

import re
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from datetime import time as dtime
from typing import Any

from pydantic import BaseModel
from sqlalchemy import bindparam, func, select, text
from sqlalchemy.orm import Session, sessionmaker

from app.agents.config import AgentSettings
from app.agents.ledger import RunLedger
from app.agents.schemas import (
    FetchRssIn,
    FetchWebpageIn,
    FinishIn,
    GetCreatorDemandIn,
    GetRecentSourceArticlesIn,
    SearchArticlesIn,
    SearchBrandsIn,
    SearchEventsIn,
    SearchWebIn,
    SubmitDiscoveryCandidateIn,
)
from app.agents.search import SearchError, SearchProvider, SearchUnavailable
from app.agents.untrusted import TRUST_NOTE, clean, looks_like_injection
from app.agents.web import HTML_TYPES, decode, extract
from app.crawler.normalize import normalize_article_url
from app.models import Article, Brand, CreatorProfile, Source
from app.normalization import normalize_name
from app.taxonomy import CATEGORIES

CATEGORY_LABELS = {c.id: c.label for c in CATEGORIES}
_WORD = re.compile(r"[^\W_]+", re.UNICODE)
_LIKE_ESCAPE = str.maketrans({"\\": "\\\\", "%": "\\%", "_": "\\_"})


class ToolFailure(Exception):
    """An expected tool error: reported to the model as {"error": ...} and traced as status=error."""


@dataclass
class ToolOutcome:
    result: dict[str, Any]
    summary: str
    status: str = "ok"
    evidence_refs: list[str] = field(default_factory=list)
    terminal_status: str | None = None  # set by submit/finish: ends the run
    decision_summary: str | None = None


@dataclass(frozen=True)
class ToolDef:
    name: str
    description: str
    input_model: type[BaseModel]
    budget: str | None  # counter name in Budgets, or None
    handler: Callable[[ToolContext, Any], ToolOutcome]


@dataclass
class ToolContext:
    session_factory: sessionmaker[Session]
    settings: AgentSettings
    ledger: RunLedger
    search_provider: SearchProvider
    run_id: uuid.UUID
    embedding_model: str
    embedding_revision: str
    now: Callable[[], datetime] = lambda: datetime.now(UTC)
    fetcher_factory: Callable[[], Any] | None = None  # -> FeedFetcher (lazy; tests inject mocks)
    crawler_factory: Callable[[], Any] | None = None  # -> RssCrawler
    sequence: int = 0  # sequence number of the step being executed
    submitter: Callable[[ToolContext, Any], ToolOutcome] | None = None
    query_embedder: Any = None  # app.embeddings.client.QueryEmbedder; None -> keyword search only
    task_spec: Any = None  # app.agents.routing.TaskSpec: research-task success criteria (None: manual runs)
    _fetcher: Any = None
    _crawler: Any = None
    _robots: Any = None

    def fetcher(self):
        if self._fetcher is None:
            self._fetcher = self.fetcher_factory() if self.fetcher_factory else _default_fetcher(self.settings)
        return self._fetcher

    def robots(self):
        if self._robots is None:
            from app.crawler.robots import RobotsPolicy

            self._robots = RobotsPolicy(self.fetcher(), self.settings.agent_user_agent)
        return self._robots

    def crawler(self):
        if self._crawler is None:
            self._crawler = self.crawler_factory() if self.crawler_factory else _default_crawler(self)
        return self._crawler

    def close(self) -> None:
        for obj in (self._crawler, self._fetcher):
            if obj is not None:
                obj.close()


def _crawler_settings(settings: AgentSettings, **overrides):
    from app.crawler.config import CrawlerSettings

    return CrawlerSettings(database_url=settings.database_url, **overrides)


def _default_fetcher(settings: AgentSettings):
    from app.crawler.fetch import FeedFetcher

    return FeedFetcher(_crawler_settings(settings, rss_user_agent=settings.agent_user_agent, rss_max_retries=1,
                                         rss_max_response_bytes=settings.agent_webpage_max_bytes))


def _default_crawler(ctx: ToolContext):
    from app.crawler.service import RssCrawler

    return RssCrawler(ctx.session_factory, _crawler_settings(ctx.settings))


# --- helpers -------------------------------------------------------------------------------


def _iso(value: datetime | None) -> str | None:
    return value.astimezone(UTC).isoformat(timespec="minutes") if value else None


def _day_bounds(model) -> tuple[datetime | None, datetime | None]:
    start = datetime.combine(model.date_from, dtime.min, UTC) if getattr(model, "date_from", None) else None
    end = datetime.combine(model.date_to, dtime.max, UTC) if getattr(model, "date_to", None) else None
    return start, end


def _tsquery_text(query: str) -> str | None:
    words = [w for w in _WORD.findall(query.casefold()) if len(w) > 1][:10]
    return " or ".join(words) if words else None


def _article_payloads(ctx: ToolContext, s: Session, rows: list[tuple[Article, str]],
                      extra: dict[uuid.UUID, dict] | None = None) -> tuple[list[dict], list[str]]:
    """Register stored articles in the ledger and build their (bounded) model-facing view."""
    ids = [a.id for a, _ in rows]
    brands: dict[uuid.UUID, list[dict]] = {}
    events: dict[uuid.UUID, list[str]] = {}
    if ids:
        for article_id, brand_id, name in s.execute(text(
            "SELECT ab.article_id, b.id, b.name FROM article_brands ab JOIN brands b ON b.id = ab.brand_id "
            "WHERE ab.article_id IN :ids ORDER BY b.name").bindparams(bindparam("ids", expanding=True)),
                {"ids": ids}):
            brands.setdefault(article_id, []).append({"brand_id": str(brand_id), "name": name})
            ctx.ledger.seen_brand_ids.add(brand_id)
        for article_id, event_id in s.execute(text(
            "SELECT article_id, event_id FROM event_articles WHERE article_id IN :ids")
                .bindparams(bindparam("ids", expanding=True)), {"ids": ids}):
            events.setdefault(article_id, []).append(str(event_id))
            ctx.ledger.seen_event_ids.add(event_id)
    items, refs = [], []
    retrieved = ctx.now()
    for article, source_name in rows:
        record = ctx.ledger.add(
            "A", str(article.id), kind="stored_article", url=article.url, normalized_url=article.normalized_url,
            title=article.title, text=f"{article.title}\n{article.summary or ''}", retrieved_at=retrieved,
            tool_sequence=ctx.sequence, published_at=article.published_at, article_id=article.id,
            source_id=article.source_id,
        )
        refs.append(record.ref)
        item = {
            "ref": record.ref, "source": source_name, "source_id": str(article.source_id),
            "published_at": _iso(article.published_at),
            "url": article.url, "untrusted_title": clean(article.title, 300),
            "untrusted_summary": clean(article.summary, 400),
            "linked_brands": brands.get(article.id, []), "event_ids": events.get(article.id, []),
        }
        if extra and article.id in extra:
            item.update(extra[article.id])
        if looks_like_injection(article.title, article.summary):
            item["possible_prompt_injection"] = True
        items.append(item)
    return items, refs


# --- tools ---------------------------------------------------------------------------------


def get_creator_demand(ctx: ToolContext, args: GetCreatorDemandIn) -> ToolOutcome:
    k = ctx.settings.agent_demand_min_count
    if ctx.settings.agent_public_only:  # hosted model: generic taxonomy labels only, no platform statistics
        with ctx.session_factory() as s:
            cats = s.scalars(select(func.unnest(CreatorProfile.categories)).where(
                CreatorProfile.onboarding_completed_at.is_not(None)).distinct()).all()
        labels = sorted(CATEGORY_LABELS[c] for c in cats if c in CATEGORY_LABELS)
        note = "Content categories creators on the platform work in (labels only; no counts or individuals)."
        if not labels:
            note += " No creator demand is registered yet: any category may be considered."
        return ToolOutcome({"categories": [{"label": label} for label in labels], "note": note},
                           f"{len(labels)} category labels (public-only mode)")
    with ctx.session_factory() as s:
        cat = func.unnest(CreatorProfile.categories).label("category")
        sub = select(cat).where(CreatorProfile.onboarding_completed_at.is_not(None)).subquery()
        rows = s.execute(select(sub.c.category, func.count()).group_by(sub.c.category)
                         .order_by(func.count().desc(), sub.c.category)).all()
        total = s.scalar(select(func.count()).select_from(CreatorProfile)
                         .where(CreatorProfile.onboarding_completed_at.is_not(None))) or 0
    categories = [
        {"category": c, "label": CATEGORY_LABELS.get(c, c), "creators": n if n >= k else f"<{k}"}
        for c, n in rows if c in CATEGORY_LABELS
    ]
    result = {
        "creators_onboarded": total if total >= k else f"<{k}",
        "categories": categories,
        "note": "Aggregated platform demand only (no individual creators). Counts below "
                f"{k} are suppressed for privacy.",
    }
    if not categories:
        result["note"] += " No creator demand is registered yet: any category may be considered."
    return ToolOutcome(result, f"{len(categories)} categories with demand (k={k})")


def _search_service(ctx: ToolContext):
    from app.search.service import SearchService

    return SearchService(ctx.session_factory, ctx.query_embedder)


def _match_kind(r) -> str:
    if r.exact_match:
        return "exact_name"
    return "keyword" if r.keyword_rank else "semantic_only"


def search_brands(ctx: ToolContext, args: SearchBrandsIn) -> ToolOutcome:
    """Registered brands via the shared search service: exact name/alias, substring, domain, industry key and
    full-text matches, fused (RRF) with semantic brand similarity when query embeddings are available."""
    if not normalize_name(args.query):
        raise ToolFailure("query has no letters or digits")
    mode = "hybrid" if ctx.query_embedder is not None else "keyword"
    result = _search_service(ctx).search(args.query, types=("brands",), mode=mode, limit=args.limit)
    ranked = result.ranked.get("brands", [])
    with ctx.session_factory() as s:
        by_id = {b.id: b for b in s.scalars(select(Brand).where(Brand.id.in_([r.id for r in ranked])))}
        items = []
        for r in ranked:
            b = by_id[r.id]
            ctx.ledger.seen_brand_ids.add(b.id)
            if b.website:
                try:
                    ctx.ledger.allowed_fetch_urls.add(normalize_article_url(b.website, b.website)[1])
                except ValueError:
                    pass
            items.append({
                "brand_id": str(b.id), "name": b.name, "website": b.website,
                "aliases": sorted(a.alias for a in b.aliases),
                "industries": sorted(t.key for t in b.terms if t.classification_type == "industry"),
                "match": _match_kind(r),
            })
    note = ("Only registered brands are listed. A brand not found here may be proposed by name (never invent ids). "
            "match=semantic_only means a related brand, not the one named in the query.")
    payload = {"brands": items, "search_mode": result.mode, "note": note}
    if result.degraded_reason:
        payload["semantic_search"] = "unavailable"
    return ToolOutcome(payload, f"{len(items)} registered brands for {args.query!r}")


def search_articles(ctx: ToolContext, args: SearchArticlesIn) -> ToolOutcome:
    if args.query and not args.similar_to_ref:
        return _search_articles_ranked(ctx, args)
    start, end = _day_bounds(args)
    effective = "COALESCE(a.published_at, a.fetched_at)"
    where, params, order = ["s.is_active"], {"limit": args.limit}, f"{effective} DESC"
    select_extra, join_extra = "", ""
    if args.query:
        tsq = _tsquery_text(args.query)
        if not tsq:
            raise ToolFailure("query has no searchable words")
        where.append("to_tsvector('english'::regconfig, (a.title || ' '::text) || COALESCE(a.summary, ''::text)) "
                     "@@ websearch_to_tsquery('english', :tsq)")
        params["tsq"] = tsq
        order = ("ts_rank(to_tsvector('english'::regconfig, (a.title || ' '::text) || COALESCE(a.summary, ''::text)), "
                 f"websearch_to_tsquery('english', :tsq)) DESC, {effective} DESC")
    if args.brand_id:
        where.append("EXISTS (SELECT 1 FROM article_brands ab WHERE ab.article_id = a.id AND ab.brand_id = :brand)")
        params["brand"] = args.brand_id
    if start:
        where.append(f"{effective} >= :start")
        params["start"] = start
    if end:
        where.append(f"{effective} <= :end")
        params["end"] = end
    if args.similar_to_ref:
        record = ctx.ledger.evidence.get(args.similar_to_ref)
        if record is None or record.article_id is None:
            raise ToolFailure(f"{args.similar_to_ref} is not a stored-article ref issued in this run")
        join_extra = ("JOIN article_embeddings e ON e.article_id = a.id AND e.model_name = :model "
                      "AND e.model_revision = :rev "
                      "JOIN article_embeddings q ON q.article_id = :ref_article AND q.model_name = :model "
                      "AND q.model_revision = :rev")
        select_extra = ", 1 - (e.embedding <=> q.embedding) AS cosine"
        where.append("a.id <> :ref_article")
        params.update(model=ctx.embedding_model, rev=ctx.embedding_revision, ref_article=record.article_id)
        order = "e.embedding <=> q.embedding"
    sql = (f"SELECT a.id, s.name{select_extra} FROM articles a JOIN sources s ON s.id = a.source_id {join_extra} "
           f"WHERE {' AND '.join(where)} ORDER BY {order} LIMIT :limit")
    with ctx.session_factory() as s:
        found = s.execute(text(sql), params).all()
        by_id = {a.id: a for a in s.scalars(select(Article).where(Article.id.in_([r[0] for r in found])))}
        rows = [(by_id[r[0]], r[1]) for r in found]
        extra = {r[0]: {"cosine_similarity": round(float(r[2]), 3)} for r in found} if args.similar_to_ref else None
        items, refs = _article_payloads(ctx, s, rows, extra)
    return ToolOutcome({"articles": items, "note": TRUST_NOTE}, f"{len(items)} stored articles", evidence_refs=refs)


def _search_articles_ranked(ctx: ToolContext, args: SearchArticlesIn) -> ToolOutcome:
    """Query text: the shared search service (hybrid RRF of full-text and semantic article search in the
    active embedding version; keyword only if query embeddings are unavailable). Active sources only."""
    from app.search.service import SearchFilters

    if not _tsquery_text(args.query):
        raise ToolFailure("query has no searchable words")
    start, end = _day_bounds(args)
    mode = "hybrid" if ctx.query_embedder is not None else "keyword"
    result = _search_service(ctx).search(
        args.query, types=("articles",), mode=mode, limit=args.limit,
        filters=SearchFilters(brand_id=args.brand_id, published_after=start, published_before=end))
    ranked = result.ranked.get("articles", [])
    with ctx.session_factory() as s:
        found = s.execute(select(Article, Source.name).join(Source, Source.id == Article.source_id)
                          .where(Article.id.in_([r.id for r in ranked]))).all()
        by_id = {a.id: (a, name) for a, name in found}
        rows = [by_id[r.id] for r in ranked]
        extra = {r.id: {"match": _match_kind(r)} for r in ranked}
        items, refs = _article_payloads(ctx, s, rows, extra)
    payload = {"articles": items, "search_mode": result.mode, "note": TRUST_NOTE}
    if result.degraded_reason:
        payload["semantic_search"] = "unavailable"
    return ToolOutcome(payload, f"{len(items)} stored articles ({result.mode})", evidence_refs=refs)


def search_events(ctx: ToolContext, args: SearchEventsIn) -> ToolOutcome:
    start, end = _day_bounds(args)
    # Phase 9: events created from discovery candidates may have no representative article; this tool shows
    # article-grouped events with their representative only.
    where, params = ["e.representative_article_id IS NOT NULL"], {"limit": args.limit}
    if args.brand_id:
        where.append("e.brand_id = :brand")
        params["brand"] = args.brand_id
    if args.query:
        tsq = _tsquery_text(args.query)
        if not tsq:
            raise ToolFailure("query has no searchable words")
        where.append("to_tsvector('english', e.name || ' ' || COALESCE(e.description, '')) "
                     "@@ websearch_to_tsquery('english', :tsq)")
        params["tsq"] = tsq
    if start:
        where.append("e.last_seen_at >= :start")
        params["start"] = start
    if end:
        where.append("e.first_seen_at <= :end")
        params["end"] = end
    sql = ("SELECT e.id, e.brand_id, b.name, e.name, e.status, e.first_seen_at, e.last_seen_at, "
           "e.representative_article_id, (SELECT count(*) FROM event_articles ea WHERE ea.event_id = e.id) "
           f"FROM events e JOIN brands b ON b.id = e.brand_id WHERE {' AND '.join(where)} "
           "ORDER BY e.last_seen_at DESC LIMIT :limit")
    with ctx.session_factory() as s:
        found = s.execute(text(sql), params).all()
        reps = {a.id: a for a in s.scalars(select(Article).where(Article.id.in_([r[7] for r in found])))}
        names = dict(s.execute(select(Source.id, Source.name).where(
            Source.id.in_([a.source_id for a in reps.values()]))).all())
        rep_items, refs = _article_payloads(ctx, s, [(reps[r[7]], names[reps[r[7]].source_id]) for r in found])
    items = []
    for row, rep in zip(found, rep_items, strict=True):
        ctx.ledger.seen_event_ids.add(row[0])
        ctx.ledger.seen_brand_ids.add(row[1])
        items.append({"event_id": str(row[0]), "brand_id": str(row[1]), "brand": row[2],
                      "untrusted_name": clean(row[3], 300), "status": row[4],
                      "first_seen_at": _iso(row[5]), "last_seen_at": _iso(row[6]), "article_count": row[8],
                      "representative_article": rep})
    note = ("Events are unverified candidates grouped automatically from articles; not sponsorships. "
            + TRUST_NOTE)
    return ToolOutcome({"events": items, "note": note}, f"{len(items)} event candidates", evidence_refs=refs)


def _recent_articles(ctx: ToolContext, s: Session, source: Source, limit: int) -> tuple[list[dict], list[str]]:
    articles = s.scalars(
        select(Article).where(Article.source_id == source.id)
        .order_by(func.coalesce(Article.published_at, Article.fetched_at).desc(), Article.id).limit(limit)
    ).all()
    return _article_payloads(ctx, s, [(a, source.name) for a in articles])


def get_recent_source_articles(ctx: ToolContext, args: GetRecentSourceArticlesIn) -> ToolOutcome:
    with ctx.session_factory() as s:
        source = s.get(Source, args.source_id)
        if source is None or not source.is_active:
            raise ToolFailure("no active registered source with that id")
        ctx.ledger.seen_source_ids.add(source.id)
        items, refs = _recent_articles(ctx, s, source, args.limit)
    return ToolOutcome({"source": source.name, "articles": items, "note": TRUST_NOTE},
                       f"{len(items)} recent articles from {source.name}", evidence_refs=refs)


def fetch_rss(ctx: ToolContext, args: FetchRssIn) -> ToolOutcome:
    with ctx.session_factory() as s:
        source = s.get(Source, args.source_id)
        if source is None or not source.is_active or source.source_type != "rss":
            raise ToolFailure("not an active registered RSS source (only registered rss sources can be refreshed)")
        name = source.name
    outcome, result = ctx.crawler().crawl_one(args.source_id)
    payload: dict[str, Any] = {"source": name, "outcome": outcome}
    if outcome == "busy":
        payload["note"] = "A scheduled crawl is running; no request was made. Use stored articles."
    elif outcome == "not_due":
        payload["note"] = "Fetched recently; the minimum refresh interval was respected (no request made)."
    elif outcome == "not_found":
        raise ToolFailure("not an active registered RSS source")
    else:
        payload.update(status=result.status, articles_inserted=result.articles_inserted,
                       duplicates_skipped=result.duplicates_skipped)
        if result.error:
            payload["error"] = result.error
    with ctx.session_factory() as s:
        items, refs = _recent_articles(ctx, s, s.get(Source, args.source_id), 5)
    payload["latest_articles"] = items
    payload["trust_note"] = TRUST_NOTE
    summary = f"{name}: {outcome}" + (f" {result.status}, {result.articles_inserted} new" if result else "")
    return ToolOutcome(payload, summary, evidence_refs=refs)


def search_web(ctx: ToolContext, args: SearchWebIn) -> ToolOutcome:
    try:
        results = ctx.search_provider.search(args.query, args.k)
    except SearchUnavailable as exc:
        raise ToolFailure(str(exc)) from None
    except SearchError as exc:
        raise ToolFailure(f"search failed: {exc}") from None
    items, refs = [], []
    retrieved = ctx.now()
    for r in results[: args.k]:
        try:
            original, normalized = normalize_article_url(r.url, r.url)
        except ValueError:
            continue  # unusable or non-public URL: dropped, never offered for fetching
        record = ctx.ledger.add("S", normalized, kind="search_result", url=original, normalized_url=normalized,
                                title=clean(r.title, 300), text=f"{r.title}\n{r.snippet}", retrieved_at=retrieved,
                                tool_sequence=ctx.sequence, published_at=r.published_at)
        refs.append(record.ref)
        item = {"ref": record.ref, "url": original, "domain": r.domain, "published_at": _iso(r.published_at),
                "untrusted_title": clean(r.title, 300), "untrusted_snippet": clean(r.snippet, 400)}
        if looks_like_injection(r.title, r.snippet):
            item["possible_prompt_injection"] = True
        items.append(item)
    note = "Search results are unverified leads: fetch the page (fetch_webpage) before relying on them. " + TRUST_NOTE
    return ToolOutcome({"results": items, "note": note}, f"{len(items)} web results via {ctx.search_provider.name}",
                       evidence_refs=refs)


def fetch_webpage(ctx: ToolContext, args: FetchWebpageIn) -> ToolOutcome:
    from app.crawler.fetch import FetchError

    try:
        original, normalized = normalize_article_url(args.url, args.url)
    except ValueError as exc:
        raise ToolFailure(f"invalid URL: {exc}") from None
    if normalized not in ctx.ledger.allowed_fetch_urls:
        raise ToolFailure("only URLs returned by a tool in this run (search results, stored articles, registered "
                          "brand websites) can be fetched")
    if ctx.settings.agent_respect_robots_txt and not ctx.robots().allowed(original):
        raise ToolFailure("robots.txt disallows this page for our user agent; not fetched")
    try:
        fetched = ctx.fetcher().fetch(original, max_bytes=ctx.settings.agent_webpage_max_bytes, max_retries=1,
                                      accept="text/html,application/xhtml+xml;q=0.9")
    except FetchError as exc:
        if exc.http_status in (401, 402, 403, 407, 451):
            raise ToolFailure(f"access restricted (HTTP {exc.http_status}); not bypassed") from None
        raise ToolFailure(f"fetch failed: {exc.message}") from None
    content_type = (fetched.content_type or "").split(";")[0].strip().lower()
    if content_type not in HTML_TYPES:
        raise ToolFailure(f"unsupported content type {content_type or 'unknown'!r} (HTML only)")
    page = extract(decode(fetched.content or b"", fetched.content_type), ctx.now())
    if len(page.text) < 200:
        raise ToolFailure("page has almost no readable text without JavaScript or sign-in; not bypassed")
    final_original, final_normalized = normalize_article_url(fetched.final_url, fetched.final_url)
    record = ctx.ledger.add("W", final_normalized, kind="webpage", url=final_original,
                            normalized_url=final_normalized, title=page.title,
                            text=f"{page.title}\n{page.description}\n{page.text}", retrieved_at=ctx.now(),
                            tool_sequence=ctx.sequence, published_at=page.published_at)
    budget = max(500, ctx.settings.agent_max_tool_result_chars - 900)
    payload = {"ref": record.ref, "url": final_original, "published_at": _iso(page.published_at),
               "untrusted_title": page.title, "untrusted_description": page.description,
               "untrusted_text": clean(page.text, budget), "text_chars_total": len(page.text),
               "note": TRUST_NOTE}
    if looks_like_injection(page.title, page.description, page.text):
        payload["possible_prompt_injection"] = True
    return ToolOutcome(payload, f"fetched {record.ref} ({len(page.text)} chars)", evidence_refs=[record.ref])


def submit_discovery_candidate(ctx: ToolContext, args: SubmitDiscoveryCandidateIn) -> ToolOutcome:
    if ctx.submitter is None:  # pragma: no cover - always wired by the orchestrator
        raise ToolFailure("submissions are not available")
    return ctx.submitter(ctx, args.candidate)


def finish(ctx: ToolContext, args: FinishIn) -> ToolOutcome:
    return ToolOutcome({"ok": True}, f"finish: {args.summary}", terminal_status="no_finding",
                       decision_summary=args.summary)


TOOLS: dict[str, ToolDef] = {t.name: t for t in (
    ToolDef("get_creator_demand", "Aggregated creator category demand on the platform (no individual creators).",
            GetCreatorDemandIn, None, get_creator_demand),
    ToolDef("search_brands", "Find REGISTERED brands by name, alias, domain or industry key; returns brand_id values.",
            SearchBrandsIn, None, search_brands),
    ToolDef("search_articles", "Search stored news articles (full-text keywords, a brand_id, a date range, or "
            "similar_to_ref for semantic neighbours of an article ref). Returns article refs (A…).",
            SearchArticlesIn, None, search_articles),
    ToolDef("search_events", "List event candidates the article pipeline grouped (per brand); returns event_id values.",
            SearchEventsIn, None, search_events),
    ToolDef("get_recent_source_articles", "Most recent stored articles of one registered source.",
            GetRecentSourceArticlesIn, None, get_recent_source_articles),
    ToolDef("fetch_rss", "Refresh one ACTIVE registered RSS source now (respects its refresh interval), then list "
            "its latest stored articles.", FetchRssIn, "rss", fetch_rss),
    ToolDef("search_web", "Web search for leads (may be disabled). Results are unverified (S refs).",
            SearchWebIn, "search", search_web),
    ToolDef("fetch_webpage", "Fetch the readable text of a page whose URL a tool returned in this run (W ref).",
            FetchWebpageIn, "webpage", fetch_webpage),
    ToolDef("submit_discovery_candidate", "Submit ONE evidence-backed finding for human review. Ends the run.",
            SubmitDiscoveryCandidateIn, "submission", submit_discovery_candidate),
    ToolDef("finish", "End the run without a finding (outcome 'no_finding') with a short summary.",
            FinishIn, None, finish),
)}


def _inline_refs(schema: dict[str, Any]) -> dict[str, Any]:
    """Inline $defs (small local models handle flat schemas better) and drop titles."""
    defs = schema.pop("$defs", {})

    def walk(node, *, names: bool = False):
        # `names`: keys of a `properties` mapping are field names (a field may be called "title"), not keywords
        if isinstance(node, dict):
            if "$ref" in node and not names:
                return walk(dict(defs[node["$ref"].split("/")[-1]]))
            return {k: walk(v, names=(k == "properties" and not names)) for k, v in node.items()
                    if names or k != "title"}
        if isinstance(node, list):
            return [walk(v) for v in node]
        return node

    return walk(schema)


def _simplify(node: Any) -> Any:
    """`anyOf: [X, null]` -> X and drop `default: null`: optional fields stay optional (not in
    `required`), and small models follow plain types far more reliably."""
    if isinstance(node, dict):
        if "anyOf" in node:
            non_null = [v for v in node["anyOf"] if v.get("type") != "null"]
            if len(non_null) == 1:
                return _simplify({**{k: v for k, v in node.items() if k not in ("anyOf", "default")}, **non_null[0]})
        return {k: _simplify(v) for k, v in node.items() if not (k == "default" and v is None)}
    if isinstance(node, list):
        return [_simplify(v) for v in node]
    return node


def _reason_last(schema: dict[str, Any]) -> dict[str, Any]:
    """Put the optional `reason` after the real parameters (measured with qwen3:1.7b: when `reason`
    came first the model invented parameter names such as `brand_name`)."""
    props = schema.get("properties")
    if isinstance(props, dict) and "reason" in props:
        props["reason"] = props.pop("reason")
    for value in schema.values():
        if isinstance(value, dict):
            _reason_last(value)
    return schema


def tool_specs():
    from app.agents.llm import ToolSpec

    return tuple(ToolSpec(t.name, t.description,
                          _reason_last(_simplify(_inline_refs(t.input_model.model_json_schema()))))
                 for t in TOOLS.values())


def timed(fn: Callable[[], ToolOutcome]) -> tuple[ToolOutcome, int]:
    started = time.monotonic()
    outcome = fn()
    return outcome, int((time.monotonic() - started) * 1000)


__all__ = ["TOOLS", "ToolContext", "ToolDef", "ToolFailure", "ToolOutcome", "timed", "tool_specs"]
