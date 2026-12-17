"""Niche taxonomy: read for creators/admins, write for admins (X-Admin-API-Key, backend port only).
Brand<->niche links are curated by admins (`PUT /brands/{id}/niches`); nothing assigns them automatically."""

from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.admin import AdminOnly, Viewer
from app.db import get_db
from app.models import Brand, BrandNiche, Niche
from app.niches import NicheError, create_niche, set_brand_niches, update_niche

router = APIRouter(tags=["niches"])
DbSession = Annotated[Session, Depends(get_db)]


class NicheIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=100)
    slug: str = Field(min_length=1, max_length=80)
    description: str | None = Field(default=None, max_length=1000)
    parent_id: uuid.UUID | None = None
    keywords: list[str] = Field(default_factory=list, max_length=30)
    is_active: bool = True


class NichePatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str | None = Field(default=None, min_length=1, max_length=100)
    description: str | None = Field(default=None, max_length=1000)
    parent_id: uuid.UUID | None = None
    keywords: list[str] | None = Field(default=None, max_length=30)
    is_active: bool | None = None


class BrandNichesIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    niche_ids: list[uuid.UUID] = Field(max_length=50)


def niche_out(n: Niche) -> dict:
    return {"id": str(n.id), "name": n.name, "slug": n.slug, "description": n.description,
            "parent_id": str(n.parent_id) if n.parent_id else None, "keywords": list(n.keywords),
            "is_active": n.is_active}


def _unprocessable(exc: Exception) -> HTTPException:
    return HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc))


@router.get("/niches")
def list_niches(viewer: Viewer, db: DbSession, include_inactive: bool = False) -> dict:
    if include_inactive and not viewer.is_admin:
        raise HTTPException(status.HTTP_403_FORBIDDEN, detail="include_inactive requires admin access")
    query = select(Niche).order_by(Niche.name)
    if not include_inactive:
        query = query.where(Niche.is_active.is_(True))
    return {"items": [niche_out(n) for n in db.scalars(query)]}


@router.post("/niches", status_code=status.HTTP_201_CREATED, dependencies=[AdminOnly])
def post_niche(body: NicheIn, db: DbSession) -> dict:
    try:
        niche = create_niche(db, **body.model_dump())
        db.commit()
    except NicheError as exc:
        db.rollback()
        raise _unprocessable(exc) from exc
    except IntegrityError as exc:  # concurrent duplicate slug or cycle (DB backstops)
        db.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT, detail="Niche conflicts with an existing one") from exc
    return niche_out(niche)


@router.patch("/niches/{niche_id}", dependencies=[AdminOnly])
def patch_niche(niche_id: uuid.UUID, body: NichePatch, db: DbSession) -> dict:
    niche = db.get(Niche, niche_id)
    if niche is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Niche not found")
    try:
        update_niche(db, niche, body.model_dump(exclude_unset=True))
        db.commit()
    except NicheError as exc:
        db.rollback()
        raise _unprocessable(exc) from exc
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT, detail="Change refused by the niche hierarchy rules") from exc
    return niche_out(niche)


@router.get("/brands/{brand_id}/niches")
def get_brand_niches(brand_id: uuid.UUID, viewer: Viewer, db: DbSession) -> dict:
    brand = db.get(Brand, brand_id)
    if brand is None or (not brand.is_active and not viewer.is_admin):
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Brand not found")
    rows = db.execute(select(Niche, BrandNiche.assignment_method).join(BrandNiche, BrandNiche.niche_id == Niche.id)
                      .where(BrandNiche.brand_id == brand_id, Niche.is_active.is_(True)).order_by(Niche.name)).all()
    return {"items": [niche_out(n) | {"assignment_method": m} for n, m in rows]}


@router.put("/brands/{brand_id}/niches", dependencies=[AdminOnly])
def put_brand_niches(brand_id: uuid.UUID, body: BrandNichesIn, db: DbSession) -> dict:
    if db.get(Brand, brand_id) is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Brand not found")
    try:
        set_brand_niches(db, brand_id, body.niche_ids, "manual")
        db.commit()
    except NicheError as exc:
        db.rollback()
        raise _unprocessable(exc) from exc
    return {"brand_id": str(brand_id), "niche_ids": [str(i) for i in body.niche_ids]}
