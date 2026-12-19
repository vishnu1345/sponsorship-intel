"""Observed external creator <-> brand relationships (MS1). Research subjects only: no link to registered users or to the
private creator CRM, no names/emails/contact data, only public platform handles. Idempotent per (brand, creator, type)."""

from __future__ import annotations

import re
import uuid
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.evidence.taxonomy import COMPENSATION_BASES, COMPENSATION_TYPES, PLATFORMS, RELATIONSHIP_TYPES
from app.models import (
    Brand,
    BrandCreatorRelationship,
    CreatorPlatformIdentity,
    EvidenceRecord,
    ObservedCreator,
    RelationshipEvidence,
)

_HANDLE = re.compile(r"^[a-z0-9._-]{1,60}$")


def normalize_handle(handle: str) -> str:
    h = handle.strip().lstrip("@").lower()
    if not _HANDLE.match(h):
        raise ValueError("not a valid public platform handle")
    return h


def get_or_create_creator(s: Session, platform: str, handle: str, *, platform_account_id: str | None = None,
                          profile_url: str | None = None, is_synthetic: bool = False,
                          created_by_adapter: str | None = None) -> ObservedCreator:
    if platform not in PLATFORMS:
        raise ValueError(f"unknown platform {platform!r}")
    h = normalize_handle(handle)
    ident = s.scalar(select(CreatorPlatformIdentity).where(CreatorPlatformIdentity.platform == platform,
                                                           CreatorPlatformIdentity.handle == h))
    if ident:
        creator = s.get(ObservedCreator, ident.observed_creator_id)
        if creator.is_synthetic != is_synthetic:
            raise ValueError("a platform identity cannot be both synthetic and real")
        return creator
    creator = ObservedCreator(id=uuid.uuid4(), is_synthetic=is_synthetic, created_by_adapter=created_by_adapter)
    s.add(creator)
    s.flush()
    s.add(CreatorPlatformIdentity(observed_creator_id=creator.id, is_synthetic=is_synthetic, platform=platform, handle=h,
                                  platform_account_id=platform_account_id, profile_url=(profile_url or None)))
    s.flush()
    return creator


def record_relationship(s: Session, *, brand_id: uuid.UUID, creator: ObservedCreator, relationship_type: str,
                        evidence_id: uuid.UUID, compensation_type: str = "unknown", compensation_basis: str | None = None,
                        observed_at: datetime | None = None) -> BrandCreatorRelationship:
    """Only RESOLVED registry brands can form relationships. `paid` needs an explicit basis, otherwise it is downgraded."""
    if relationship_type not in RELATIONSHIP_TYPES:
        raise ValueError(f"unknown relationship_type {relationship_type!r}")
    if compensation_type not in COMPENSATION_TYPES:
        raise ValueError(f"unknown compensation_type {compensation_type!r}")
    brand = s.get(Brand, brand_id)
    if brand is None or not brand.is_active or brand.merged_into_id is not None:
        raise ValueError("relationships need a resolved, active registry brand")
    ev = s.get(EvidenceRecord, evidence_id)
    if ev is None:
        raise ValueError("unknown evidence")
    if ev.is_synthetic != creator.is_synthetic:
        raise ValueError("synthetic and real rows cannot be mixed")
    if compensation_type == "paid" and compensation_basis not in COMPENSATION_BASES:
        compensation_type, compensation_basis = "unknown", None
    seen = observed_at or ev.observed_at or datetime.now(UTC)
    rel = s.scalar(select(BrandCreatorRelationship).where(
        BrandCreatorRelationship.brand_id == brand_id, BrandCreatorRelationship.observed_creator_id == creator.id,
        BrandCreatorRelationship.relationship_type == relationship_type).with_for_update())
    created = rel is None
    if created:
        rel = BrandCreatorRelationship(
            id=uuid.uuid4(), brand_id=brand_id, observed_creator_id=creator.id, is_synthetic=creator.is_synthetic,
            relationship_type=relationship_type, compensation_type=compensation_type,
            compensation_basis=compensation_basis if compensation_type == "paid" else None,
            first_observed_at=seen, last_observed_at=seen, observation_count=1)
        s.add(rel)
        s.flush()
    inserted = s.execute(insert(RelationshipEvidence).values(
        relationship_id=rel.id, evidence_id=evidence_id, is_synthetic=creator.is_synthetic, observed_at=seen)
        .on_conflict_do_nothing(index_elements=["relationship_id", "evidence_id"]).returning(RelationshipEvidence.evidence_id)).first()
    if inserted and not created:  # a repeated observation of the same evidence is not a new observation
        rel.observation_count += 1
        rel.first_observed_at, rel.last_observed_at = min(rel.first_observed_at, seen), max(rel.last_observed_at, seen)
    if rel.compensation_type in ("unknown", "unspecified") and compensation_type not in ("unknown", "unspecified"):
        rel.compensation_type = compensation_type
        rel.compensation_basis = compensation_basis if compensation_type == "paid" else None
    s.flush()
    return rel
