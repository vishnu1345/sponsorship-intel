"""Brand registry (shared platform data; no tenant ownership).

Reads: authenticated creators (active brands only) or admins (X-Admin-API-Key, may include inactive).
Writes: admin only.
"""

import uuid

from fastapi import APIRouter, HTTPException, Query, status
from sqlalchemy import exists, func, select
from sqlalchemy.exc import IntegrityError

from app.admin import AdminOnly, Viewer
from app.deps import DbSession
from app.models import Brand, BrandAlias, BrandTaxonomyTerm, brand_classifications
from app.normalization import normalize_name
from app.registry_schemas import BrandCreate, BrandOut, BrandTaxonomyOut, BrandUpdate, BrandWriteOut, Page
from app.registry_service import (
    RegistryConflict,
    RegistryValidationError,
    brand_out,
    ensure_no_brand_conflict,
    load_terms,
    possible_duplicates,
    set_brand_aliases,
    set_brand_name,
    set_brand_terms,
    set_brand_website,
    term_out,
)
from app.routers.registry_common import (
    DEFAULT_PAGE,
    DEFAULT_SIZE,
    PageParam,
    PageSizeParam,
    raise_conflict,
    raise_validation,
)

router = APIRouter(tags=["brands"])

NOT_FOUND = "Brand not found"


def _escape_like(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _term_filter(db: DbSession, kind: str, key: str, param: str):
    term_id = db.scalar(
        select(BrandTaxonomyTerm.id).where(BrandTaxonomyTerm.classification_type == kind, BrandTaxonomyTerm.key == key)
    )
    if term_id is None:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=[{"type": "value_error", "loc": ["query", param], "msg": f"Unknown {param.replace('_', ' ')}: {key[:64]}"}],
        )
    return exists().where(brand_classifications.c.brand_id == Brand.id, brand_classifications.c.term_id == term_id)


@router.get("/brand-taxonomy", response_model=BrandTaxonomyOut)
def get_brand_taxonomy(viewer: Viewer, db: DbSession) -> BrandTaxonomyOut:
    terms = db.scalars(
        select(BrandTaxonomyTerm).where(BrandTaxonomyTerm.is_active.is_(True)).order_by(BrandTaxonomyTerm.sort_order)
    ).all()
    return BrandTaxonomyOut(
        industries=[term_out(t) for t in terms if t.classification_type == "industry"],
        business_models=[term_out(t) for t in terms if t.classification_type == "business_model"],
    )


@router.get("/brands", response_model=Page[BrandOut])
def list_brands(
    viewer: Viewer,
    db: DbSession,
    page: PageParam = DEFAULT_PAGE,
    page_size: PageSizeParam = DEFAULT_SIZE,
    q: str | None = Query(default=None, max_length=100, description="Name or alias search (normalized substring)"),
    industry: str | None = Query(default=None, max_length=64),
    business_model: str | None = Query(default=None, max_length=64),
    include_inactive: bool = Query(default=False, description="Admins only"),
) -> Page[BrandOut]:
    if include_inactive and not viewer.is_admin:
        raise HTTPException(status.HTTP_403_FORBIDDEN, detail="include_inactive requires admin access")
    conditions = []
    if not include_inactive:
        conditions.append(Brand.is_active.is_(True))
    if q is not None and (needle := normalize_name(q)):
        pattern = f"%{_escape_like(needle)}%"
        alias_match = exists().where(BrandAlias.brand_id == Brand.id, BrandAlias.normalized_alias.like(pattern, escape="\\"))
        conditions.append(Brand.normalized_name.like(pattern, escape="\\") | alias_match)
    if industry:
        conditions.append(_term_filter(db, "industry", industry, "industry"))
    if business_model:
        conditions.append(_term_filter(db, "business_model", business_model, "business_model"))

    total = db.scalar(select(func.count()).select_from(Brand).where(*conditions)) or 0
    rows = db.scalars(
        select(Brand).where(*conditions).order_by(Brand.normalized_name, Brand.id)
        .offset((page - 1) * page_size).limit(page_size)
    ).all()
    return Page[BrandOut](items=[brand_out(b) for b in rows], total=total, page=page, page_size=page_size)


@router.get("/brands/{brand_id}", response_model=BrandOut)
def get_brand(brand_id: uuid.UUID, viewer: Viewer, db: DbSession) -> BrandOut:
    brand = db.get(Brand, brand_id)
    if brand is None or (not brand.is_active and not viewer.is_admin):
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail=NOT_FOUND)
    return brand_out(brand)


def _commit_brand(db: DbSession, brand: Brand) -> None:
    try:
        db.flush()
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT, detail="Brand conflicts with an existing brand") from None


@router.post("/brands", response_model=BrandWriteOut, status_code=status.HTTP_201_CREATED, dependencies=[AdminOnly])
def create_brand(body: BrandCreate, db: DbSession) -> BrandWriteOut:
    brand = Brand(discovery_method="manual", is_active=body.is_active)
    try:
        set_brand_name(brand, body.name)
        set_brand_website(brand, body.website)
        brand.description = body.description
        brand.logo_url = body.logo_url
        brand.country_code = body.country_code
        brand.terms = load_terms(db, "industry", body.industries, "industries") + load_terms(
            db, "business_model", body.business_models, "business_models"
        )
        set_brand_aliases(brand, body.aliases)
        ensure_no_brand_conflict(db, brand)
    except RegistryValidationError as err:
        raise_validation(err)
    except RegistryConflict as err:
        raise_conflict(err)
    db.add(brand)
    _commit_brand(db, brand)
    return BrandWriteOut(**brand_out(brand).model_dump(), possible_duplicates=possible_duplicates(db, brand))


@router.patch("/brands/{brand_id}", response_model=BrandWriteOut, dependencies=[AdminOnly])
def update_brand(brand_id: uuid.UUID, body: BrandUpdate, db: DbSession) -> BrandWriteOut:
    brand = db.get(Brand, brand_id)
    if brand is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail=NOT_FOUND)
    fields = body.model_fields_set
    try:
        if "name" in fields:
            set_brand_name(brand, body.name)  # type: ignore[arg-type]
        if "website" in fields:
            set_brand_website(brand, body.website)
        for attr in ("description", "logo_url", "country_code", "is_active"):
            if attr in fields:
                setattr(brand, attr, getattr(body, attr))
        if "industries" in fields:
            set_brand_terms(brand, "industry", load_terms(db, "industry", body.industries or [], "industries"))
        if "business_models" in fields:
            set_brand_terms(brand, "business_model",
                            load_terms(db, "business_model", body.business_models or [], "business_models"))
        if "aliases" in fields or "name" in fields:
            set_brand_aliases(brand, body.aliases if "aliases" in fields else [a.alias for a in brand.aliases])
        ensure_no_brand_conflict(db, brand)
    except RegistryValidationError as err:
        db.rollback()
        raise_validation(err)
    except RegistryConflict as err:
        db.rollback()
        raise_conflict(err)
    _commit_brand(db, brand)
    db.refresh(brand)
    return BrandWriteOut(**brand_out(brand).model_dump(), possible_duplicates=possible_duplicates(db, brand))
