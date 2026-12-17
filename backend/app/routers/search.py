"""GET /search: shared platform intelligence (articles, brands, niches); creators and admins.

Never searched: creator profiles or any tenant data, source administration fields, agent runs/traces, and
discovery candidates (pending review findings are not verified opportunities).
"""

from __future__ import annotations

import logging
import uuid
from datetime import UTC, date, datetime, time
from functools import lru_cache
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from sqlalchemy import select
from sqlalchemy.exc import OperationalError

from app.admin import Viewer
from app.config import Settings, get_settings
from app.crawler.logfmt import kv
from app.db import get_sessionmaker
from app.embeddings.client import HttpQueryEmbedder
from app.models import BrandTaxonomyTerm
from app.rate_limit import limiter
from app.search.service import TYPES, SearchConfig, SearchFilters, SearchService, SemanticUnavailable

logger = logging.getLogger("app.search")
router = APIRouter(tags=["search"])

ALLOWED_PARAMS = {"q", "type", "mode", "limit", "brand_id", "source_id", "industry", "published_after",
                  "published_before"}
MAX_LIMIT = 20


@lru_cache
def _embedder(url: str, timeout: float, concurrency: int) -> HttpQueryEmbedder:
    return HttpQueryEmbedder(url, timeout=timeout, concurrency=concurrency)


def get_search_service(settings: Annotated[Settings, Depends(get_settings)]) -> SearchService:
    embedder = (_embedder(settings.query_embedding_url, settings.query_embedding_timeout_seconds,
                          settings.query_embedding_concurrency) if settings.query_embedding_url else None)
    return SearchService(get_sessionmaker(), embedder, SearchConfig(
        candidate_pool=settings.search_candidate_pool, rrf_k=settings.search_rrf_k,
        hnsw_ef_search=settings.search_hnsw_ef_search, statement_timeout_ms=settings.search_statement_timeout_ms,
        max_limit=MAX_LIMIT))


def _rate_limit(request: Request, viewer: Viewer, settings: Settings) -> None:
    if settings.search_rate_limit_max == 0:
        return
    who = "admin" if viewer.is_admin else str(viewer.user.id)
    retry = limiter.hit(f"search|{who}", settings.search_rate_limit_max, settings.search_rate_limit_window_seconds)
    if retry is not None:
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, detail="Too many search requests. Try again later.",
                            headers={"Retry-After": str(retry)})


def _bound(value: date | None, end: bool) -> datetime | None:
    if value is None:
        return None
    return datetime.combine(value, time.max if end else time.min, tzinfo=UTC)


@router.get("/search")
def search(
    request: Request,
    viewer: Viewer,
    settings: Annotated[Settings, Depends(get_settings)],
    service: Annotated[SearchService, Depends(get_search_service)],
    q: str = Query(min_length=1, max_length=200, description="Search text (any language)"),
    type: Literal["all", "articles", "brands", "niches"] = Query(default="all"),  # noqa: A002
    mode: Literal["semantic", "keyword", "hybrid"] = Query(default="hybrid"),
    limit: int = Query(default=5, ge=1, le=MAX_LIMIT),
    brand_id: uuid.UUID | None = Query(default=None, description="Articles linked to this brand"),
    source_id: uuid.UUID | None = Query(default=None, description="Articles from this source"),
    industry: str | None = Query(default=None, max_length=64, description="Industry key (articles via linked brands, brands)"),
    published_after: date | None = Query(default=None, description="Articles published on or after (UTC day)"),
    published_before: date | None = Query(default=None, description="Articles published on or before (UTC day)"),
) -> dict:
    unknown = sorted(set(request.query_params) - ALLOWED_PARAMS)
    if unknown:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, detail=f"Unknown query parameters: {', '.join(unknown)}")
    if not q.strip():
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, detail="q must contain text")
    if published_after and published_before and published_after > published_before:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, detail="published_after must be on or before published_before")
    if industry is not None:
        with get_sessionmaker()() as s:
            known = s.scalar(select(BrandTaxonomyTerm.id).where(
                BrandTaxonomyTerm.classification_type == "industry", BrandTaxonomyTerm.key == industry,
                BrandTaxonomyTerm.is_active.is_(True)))
        if known is None:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, detail="Unknown industry key")
    _rate_limit(request, viewer, settings)
    types = TYPES if type == "all" else (type,)
    filters = SearchFilters(brand_id=brand_id, source_id=source_id, industry=industry,
                            published_after=_bound(published_after, False), published_before=_bound(published_before, True))
    try:
        result = service.search(q, types=types, mode=mode, limit=limit, filters=filters)
    except SemanticUnavailable as exc:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE,
                            detail=f"Semantic search is unavailable ({exc}). Use mode=keyword or mode=hybrid.") from exc
    except OperationalError as exc:  # statement_timeout or database unavailable
        logger.warning(kv("search.failed", error=type(exc.orig).__name__ if exc.orig else "OperationalError"))
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, detail="Search is temporarily unavailable") from exc
    logger.info(kv("search.query", mode=result.mode, requested=mode, types=",".join(types), took_ms=result.took_ms,
                   articles=len(result.articles), brands=len(result.brands), niches=len(result.niches),
                   degraded=bool(result.degraded_reason)))
    v = result.version
    return {
        "query": result.query,
        "mode": result.mode,
        "requested_mode": result.requested_mode,
        "types": list(types),
        "limit": result.limit,
        "embedding": ({"version": v.key, "model": v.model_name, "revision": v.model_revision} if v else None),
        "semantic_available": result.semantic_available,
        "degraded_reason": result.degraded_reason,
        "ranking": {"hybrid": "reciprocal_rank_fusion", "rrf_k": service.config.rrf_k,
                    "candidate_pool": service.config.candidate_pool,
                    "note": "semantic_similarity is cosine similarity for this model, not a probability of "
                            "relevance or sponsorship intent; result lists of different types are ranked separately"},
        "took_ms": result.took_ms,
        "articles": result.articles if "articles" in types else [],
        "brands": result.brands if "brands" in types else [],
        "niches": result.niches if "niches" in types else [],
    }
