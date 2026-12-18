"""Brand contact registry API (Phase 10). Contacts are SHARED platform intelligence (no creator ownership).

    GET   /brands/{brand_id}/contacts                 creator or admin; ranked by suitability, bounded
    POST  /brands/{brand_id}/contacts                 admin (X-Admin-API-Key, backend port only)
    PATCH /brands/{brand_id}/contacts/{contact_id}    admin: edit, classify, record verification, deactivate

Anti-harvesting: a creator may read the contacts of a brand only if one of their own leads is about that brand,
at most `limit` (<= 20) contacts per request, CONTACTS_RATE_LIMIT_MAX requests per window. Creators never see
inactive or invalid contacts, internal notes, normalization or discovery metadata, or any creator CRM data.
"""

from __future__ import annotations

import dataclasses
import uuid
from datetime import UTC, datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import exists, select

from app.admin import AdminOnly, Viewer
from app.config import Settings, get_settings
from app.contacts.config import CONTACT_TYPES, DEFAULT_POLICY, DEPARTMENTS, SOURCE_KINDS, VERIFICATION_STATUSES
from app.contacts.service import (
    ContactInput,
    ContactValidationError,
    DuplicateContact,
    create_contact,
    effective_status,
    rank_contacts,
    update_contact,
)
from app.deps import DbSession
from app.models import Brand, BrandContact, CreatorProfile, Lead
from app.rate_limit import limiter

router = APIRouter(tags=["brand-contacts"])

ContactType = Literal[*CONTACT_TYPES]
Department = Literal[*DEPARTMENTS]
SourceKind = Literal[*SOURCE_KINDS]
VerificationStatus = Literal[*VERIFICATION_STATUSES]


class ContactCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    contact_type: ContactType
    contact_value: str = Field(min_length=3, max_length=2048)
    department: Department = "unknown"
    contact_name: str | None = Field(default=None, max_length=200)
    job_title: str | None = Field(default=None, max_length=200)
    description: str | None = Field(default=None, max_length=1000)
    source_url: str | None = Field(default=None, max_length=2048)
    source_kind: SourceKind | None = None
    verification_status: VerificationStatus = "unverified"
    last_verified_at: datetime | None = None
    is_active: bool = True
    admin_notes: str | None = Field(default=None, max_length=2000)


class ContactUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    contact_value: str | None = Field(default=None, min_length=3, max_length=2048)
    department: Department | None = None
    contact_name: str | None = Field(default=None, max_length=200)
    job_title: str | None = Field(default=None, max_length=200)
    description: str | None = Field(default=None, max_length=1000)
    source_url: str | None = Field(default=None, max_length=2048)
    source_kind: SourceKind | None = None
    verification_status: VerificationStatus | None = None
    last_verified_at: datetime | None = None
    is_active: bool | None = None
    admin_notes: str | None = Field(default=None, max_length=2000)


def _policy(settings: Settings):
    return dataclasses.replace(DEFAULT_POLICY, freshness_days=settings.contact_freshness_days)


def _admin_out(c: BrandContact, settings: Settings) -> dict:
    return {"id": str(c.id), "brand_id": str(c.brand_id), "contact_type": c.contact_type,
            "contact_value": c.contact_value, "normalized_value": c.normalized_value, "department": c.department,
            "contact_name": c.contact_name, "job_title": c.job_title, "description": c.description,
            "source_url": c.source_url, "source_kind": c.source_kind, "discovery_method": c.discovery_method,
            "verification_status": c.verification_status,
            "effective_verification_status": effective_status(c, datetime.now(UTC), _policy(settings)),
            "last_verified_at": c.last_verified_at.isoformat() if c.last_verified_at else None,
            "is_active": c.is_active, "admin_notes": c.admin_notes,
            "created_at": c.created_at.isoformat(), "updated_at": c.updated_at.isoformat()}


def _validation(exc: Exception) -> HTTPException:
    if isinstance(exc, DuplicateContact):
        return HTTPException(status.HTTP_409_CONFLICT, detail={"message": str(exc), "existing_id":
                                                               str(exc.existing_id) if exc.existing_id else None})
    return HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc))


@router.get("/brands/{brand_id}/contacts")
def list_contacts(brand_id: uuid.UUID, viewer: Viewer, db: DbSession,
                  settings: Annotated[Settings, Depends(get_settings)],
                  limit: Annotated[int, Query(ge=1, le=20)] = 10,
                  include_inactive: bool = False) -> dict:
    brand = db.get(Brand, brand_id)
    if viewer.is_admin:
        if brand is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Brand not found")
        q = select(BrandContact).where(BrandContact.brand_id == brand_id)
        if not include_inactive:
            q = q.where(BrandContact.is_active.is_(True))
        return {"items": [_admin_out(c, settings) for c in db.scalars(q.order_by(BrandContact.created_at))]}
    if include_inactive:
        raise HTTPException(status.HTTP_403_FORBIDDEN, detail="include_inactive is restricted to administrators")
    user = viewer.user
    if settings.contacts_rate_limit_max:
        retry = limiter.hit(f"contacts|{user.id}", settings.contacts_rate_limit_max,
                            settings.contacts_rate_limit_window_seconds)
        if retry is not None:
            raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, detail="Too many requests. Try again later.",
                                headers={"Retry-After": str(retry)})
    profile = db.scalar(select(CreatorProfile).where(CreatorProfile.user_id == user.id))
    allowed = profile is not None and profile.onboarding_completed_at is not None and brand is not None \
        and brand.is_active and db.scalar(select(exists().where(Lead.creator_id == profile.id,
                                                                Lead.brand_id == brand_id)))
    if not allowed:  # same answer for unknown brands and brands outside the creator's leads
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Brand not found")
    ranked = rank_contacts(list(db.scalars(select(BrandContact).where(BrandContact.brand_id == brand_id))),
                           datetime.now(UTC), _policy(settings))
    items = [{"id": str(r.contact.id), "contact_type": r.contact.contact_type,
              "contact_type_label": CONTACT_TYPES[r.contact.contact_type], "contact_value": r.contact.contact_value,
              "department": r.contact.department, "department_label": DEPARTMENTS[r.contact.department],
              "contact_name": r.contact.contact_name, "job_title": r.contact.job_title,
              "description": r.contact.description, "source_url": r.contact.source_url,
              "source_kind": r.contact.source_kind,
              "source_kind_label": SOURCE_KINDS.get(r.contact.source_kind or "", None),
              "verification_status": r.effective_status,
              "verification_label": VERIFICATION_STATUSES[r.effective_status],
              "last_verified_at": r.contact.last_verified_at.isoformat() if r.contact.last_verified_at else None,
              "needs_reverification": r.needs_reverification,
              "suitability": {"rank": r.rank, "tier": r.tier, "label": r.label, "explanation": r.explanation}}
             for r in ranked[:limit]]
    return {"brand_id": str(brand_id), "items": items, "total_available": len(ranked),
            "note": ("Public business contacts with their sources. Source verification means the contact was seen at "
                     "the cited public page on the date shown; it does not guarantee delivery, a reply, the "
                     "recipient's role or interest, or permission to send unsolicited messages. Suitability is an "
                     "ordering by documented purpose, not a likelihood of a reply.")}


@router.post("/brands/{brand_id}/contacts", status_code=status.HTTP_201_CREATED, dependencies=[AdminOnly])
def admin_create_contact(brand_id: uuid.UUID, body: ContactCreate, db: DbSession,
                         settings: Annotated[Settings, Depends(get_settings)]) -> dict:
    try:
        contact = create_contact(db, brand_id, ContactInput(**body.model_dump()), discovery_method="manual")
    except LookupError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Brand not found") from exc
    except (ContactValidationError, DuplicateContact) as exc:
        db.rollback()
        raise _validation(exc) from exc
    db.commit()
    db.refresh(contact)
    return _admin_out(contact, settings)


@router.patch("/brands/{brand_id}/contacts/{contact_id}", dependencies=[AdminOnly])
def admin_update_contact(brand_id: uuid.UUID, contact_id: uuid.UUID, body: ContactUpdate, db: DbSession,
                         settings: Annotated[Settings, Depends(get_settings)]) -> dict:
    contact = db.get(BrandContact, contact_id, with_for_update=True)
    if contact is None or contact.brand_id != brand_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Contact not found")
    changes = body.model_dump(exclude_unset=True)
    for required in ("department", "verification_status", "is_active", "contact_value"):
        if required in changes and changes[required] is None:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, detail=f"{required} cannot be null")
    try:
        update_contact(db, contact, changes)
        db.flush()
    except (ContactValidationError, DuplicateContact) as exc:
        db.rollback()
        raise _validation(exc) from exc
    db.commit()
    db.refresh(contact)
    return _admin_out(contact, settings)
