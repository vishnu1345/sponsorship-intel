"""Discovery source registry: INTERNAL infrastructure, admin only (reads and writes).

Registering a source never fetches it. Future crawlers must enforce per-source access
policies, robots.txt, site terms, rate limits and SSRF protection at fetch time.
"""

import uuid

from fastapi import APIRouter, HTTPException, Query, status
from sqlalchemy import exists, func, select
from sqlalchemy.exc import IntegrityError

from app.admin import AdminOnly
from app.deps import DbSession
from app.models import BrandTaxonomyTerm, Source, source_industries
from app.registry_schemas import Page, SourceCreate, SourceOut, SourceType, SourceUpdate
from app.registry_service import (
    RegistryConflict,
    RegistryValidationError,
    ensure_no_source_conflict,
    load_terms,
    set_source_url,
    source_out,
)
from app.routers.registry_common import (
    DEFAULT_PAGE,
    DEFAULT_SIZE,
    PageParam,
    PageSizeParam,
    raise_conflict,
    raise_validation,
)

router = APIRouter(prefix="/sources", tags=["sources (admin)"], dependencies=[AdminOnly])

NOT_FOUND = "Source not found"


def _commit(db: DbSession) -> None:
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT, detail="Source conflicts with an existing source") from None


@router.get("", response_model=Page[SourceOut])
def list_sources(
    db: DbSession,
    page: PageParam = DEFAULT_PAGE,
    page_size: PageSizeParam = DEFAULT_SIZE,
    source_type: SourceType | None = None,
    is_active: bool | None = Query(default=None, description="Filter by enabled/disabled; omit for both"),
    industry: str | None = Query(default=None, max_length=64),
) -> Page[SourceOut]:
    conditions = []
    if source_type is not None:
        conditions.append(Source.source_type == source_type)
    if is_active is not None:
        conditions.append(Source.is_active.is_(is_active))
    if industry:
        term_id = db.scalar(select(BrandTaxonomyTerm.id).where(
            BrandTaxonomyTerm.classification_type == "industry", BrandTaxonomyTerm.key == industry))
        if term_id is None:
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail=[{"type": "value_error", "loc": ["query", "industry"], "msg": f"Unknown industry: {industry[:64]}"}],
            )
        conditions.append(exists().where(source_industries.c.source_id == Source.id, source_industries.c.term_id == term_id))
    total = db.scalar(select(func.count()).select_from(Source).where(*conditions)) or 0
    rows = db.scalars(
        select(Source).where(*conditions).order_by(Source.priority.desc(), Source.name, Source.id)
        .offset((page - 1) * page_size).limit(page_size)
    ).all()
    return Page[SourceOut](items=[source_out(s) for s in rows], total=total, page=page, page_size=page_size)


@router.get("/{source_id}", response_model=SourceOut)
def get_source(source_id: uuid.UUID, db: DbSession) -> SourceOut:
    source = db.get(Source, source_id)
    if source is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail=NOT_FOUND)
    return source_out(source)


@router.post("", response_model=SourceOut, status_code=status.HTTP_201_CREATED)
def create_source(body: SourceCreate, db: DbSession) -> SourceOut:
    source = Source(
        name=body.name, homepage_url=body.homepage_url, source_type=body.source_type, language=body.language,
        country_code=body.country_code, description=body.description, priority=body.priority,
        is_active=body.is_active, origin="manual",
    )
    set_source_url(source, body.source_url)
    try:
        source.industries = load_terms(db, "industry", body.industries, "industries")
        ensure_no_source_conflict(db, source)
    except RegistryValidationError as err:
        raise_validation(err)
    except RegistryConflict as err:
        raise_conflict(err)
    db.add(source)
    _commit(db)
    db.refresh(source)
    return source_out(source)


@router.patch("/{source_id}", response_model=SourceOut)
def update_source(source_id: uuid.UUID, body: SourceUpdate, db: DbSession) -> SourceOut:
    """Partial update. Use {"is_active": false} to disable a source without deleting it."""
    source = db.get(Source, source_id)
    if source is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail=NOT_FOUND)
    fields = body.model_fields_set
    for attr in ("name", "homepage_url", "source_type", "language", "country_code", "description",
                 "priority", "is_active"):
        if attr in fields:
            setattr(source, attr, getattr(body, attr))
    if "source_url" in fields:
        set_source_url(source, body.source_url)  # type: ignore[arg-type]
    try:
        if "industries" in fields:
            source.industries = load_terms(db, "industry", body.industries or [], "industries")
        ensure_no_source_conflict(db, source)
    except RegistryValidationError as err:
        db.rollback()
        raise_validation(err)
    except RegistryConflict as err:
        db.rollback()
        raise_conflict(err)
    _commit(db)
    db.refresh(source)
    return source_out(source)
