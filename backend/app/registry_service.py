"""Registry write logic shared by the admin API and the seed script.

Duplicate policy (conservative, never auto-merges):
- Brand HARD duplicate (rejected, 409; also a unique index): same normalized_name AND same
  canonical_domain, where "no website" counts as one value.
- Brand POSSIBLE duplicates (allowed, reported for human review): same normalized name with a
  different domain, same domain with a different name (parent companies / shared sites), or
  the new name equals an existing alias (or vice versa).
- Source duplicate (rejected, 409; unique constraint): same source_type AND same
  normalization.source_identity_url(source_url) -> scheme-, www- and trailing-slash-insensitive.
"""

import uuid
from collections.abc import Iterable

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.models import Brand, BrandAlias, BrandTaxonomyTerm, Source
from app.normalization import canonical_domain, normalize_name, source_identity_url
from app.registry_schemas import BrandOut, PossibleDuplicate, SourceOut, TermOut


class RegistryValidationError(Exception):
    def __init__(self, field: str, message: str) -> None:
        super().__init__(message)
        self.field = field
        self.message = message


class RegistryConflict(Exception):
    def __init__(self, message: str, existing_id: uuid.UUID) -> None:
        super().__init__(message)
        self.message = message
        self.existing_id = existing_id


# --- taxonomy ------------------------------------------------------------------------------


def load_terms(db: Session, kind: str, keys: Iterable[str], field: str) -> list[BrandTaxonomyTerm]:
    keys = list(keys)
    if not keys:
        return []
    found = {
        t.key: t
        for t in db.scalars(
            select(BrandTaxonomyTerm).where(
                BrandTaxonomyTerm.classification_type == kind,
                BrandTaxonomyTerm.key.in_(keys),
                BrandTaxonomyTerm.is_active.is_(True),
            )
        )
    }
    unknown = [k for k in keys if k not in found]
    if unknown:
        raise RegistryValidationError(field, f"Unknown {kind.replace('_', ' ')} key(s): {', '.join(unknown)}")
    return [found[k] for k in keys]


def term_out(t: BrandTaxonomyTerm) -> TermOut:
    return TermOut(key=t.key, label=t.label)


# --- brands --------------------------------------------------------------------------------------


def brand_identity_conflict(
    db: Session, normalized_name: str, domain: str | None, exclude_id: uuid.UUID | None = None
) -> Brand | None:
    stmt = select(Brand).where(
        Brand.normalized_name == normalized_name,
        func.coalesce(Brand.canonical_domain, "") == (domain or ""),
    )
    if exclude_id is not None:
        stmt = stmt.where(Brand.id != exclude_id)
    return db.scalars(stmt).first()


def set_brand_name(brand: Brand, name: str) -> None:
    brand.name = name
    brand.normalized_name = normalize_name(name)


def set_brand_website(brand: Brand, website: str | None) -> None:
    brand.website = website
    brand.canonical_domain = canonical_domain(website) if website else None


def set_brand_terms(brand: Brand, kind: str, terms: list[BrandTaxonomyTerm]) -> None:
    brand.terms = [t for t in brand.terms if t.classification_type != kind] + terms


def set_brand_aliases(brand: Brand, aliases: list[str]) -> None:
    """Replace aliases, keeping rows whose normalized form is unchanged. An alias equal to
    the brand's own normalized name is redundant and rejected."""
    existing = {a.normalized_alias: a for a in brand.aliases}
    new: list[BrandAlias] = []
    for alias in aliases:
        norm = normalize_name(alias)
        if norm == brand.normalized_name:
            raise RegistryValidationError("aliases", f"Alias {alias[:60]!r} is the same as the brand name")
        row = existing.get(norm)
        if row is None:
            row = BrandAlias(alias=alias, normalized_alias=norm)
        else:
            row.alias = alias
        new.append(row)
    brand.aliases = new


def ensure_no_brand_conflict(db: Session, brand: Brand) -> None:
    other = brand_identity_conflict(db, brand.normalized_name, brand.canonical_domain, exclude_id=brand.id)
    if other is not None:
        raise RegistryConflict(
            "A brand with the same normalized name and domain already exists", existing_id=other.id
        )


def possible_duplicates(db: Session, brand: Brand) -> list[PossibleDuplicate]:
    alias_norms = [a.normalized_alias for a in brand.aliases]
    conditions = [Brand.normalized_name == brand.normalized_name]
    if brand.canonical_domain:
        conditions.append(Brand.canonical_domain == brand.canonical_domain)
    alias_hit = select(BrandAlias.brand_id).where(BrandAlias.normalized_alias == brand.normalized_name)
    conditions.append(Brand.id.in_(alias_hit))
    if alias_norms:
        conditions.append(Brand.normalized_name.in_(alias_norms))
    out: list[PossibleDuplicate] = []
    for other in db.scalars(select(Brand).where(or_(*conditions), Brand.id != brand.id).order_by(Brand.name)):
        if other.normalized_name == brand.normalized_name:
            reason = "same_name_different_domain"
        elif brand.canonical_domain and other.canonical_domain == brand.canonical_domain:
            reason = "same_domain"
        else:
            reason = "alias_match"
        out.append(PossibleDuplicate(id=other.id, name=other.name, canonical_domain=other.canonical_domain, reason=reason))
    return out


def brand_out(brand: Brand) -> BrandOut:
    return BrandOut(
        id=brand.id,
        name=brand.name,
        normalized_name=brand.normalized_name,
        description=brand.description,
        website=brand.website,
        canonical_domain=brand.canonical_domain,
        logo_url=brand.logo_url,
        country_code=brand.country_code,
        is_active=brand.is_active,
        discovery_method=brand.discovery_method,
        verification_state=brand.verification_state,
        industries=[term_out(t) for t in brand.terms if t.classification_type == "industry"],
        business_models=[term_out(t) for t in brand.terms if t.classification_type == "business_model"],
        aliases=[a.alias for a in brand.aliases],
        created_at=brand.created_at,
        updated_at=brand.updated_at,
    )


# --- sources ---------------------------------------------------------------------------------------


def set_source_url(source: Source, source_url: str) -> None:
    source.source_url = source_url
    source.normalized_source_url = source_identity_url(source_url)


def find_source(db: Session, source_type: str, normalized_source_url: str) -> Source | None:
    return db.scalars(
        select(Source).where(Source.source_type == source_type, Source.normalized_source_url == normalized_source_url)
    ).first()


def ensure_no_source_conflict(db: Session, source: Source) -> None:
    other = find_source(db, source.source_type, source.normalized_source_url)
    if other is not None and other.id != source.id:
        raise RegistryConflict("A source with the same type and normalized URL is already registered", existing_id=other.id)


def source_out(source: Source) -> SourceOut:
    return SourceOut(
        id=source.id,
        name=source.name,
        homepage_url=source.homepage_url,
        source_type=source.source_type,
        source_url=source.source_url,
        normalized_source_url=source.normalized_source_url,
        language=source.language,
        country_code=source.country_code,
        description=source.description,
        priority=source.priority,
        is_active=source.is_active,
        origin=source.origin,
        industries=[term_out(t) for t in source.industries],
        created_at=source.created_at,
        updated_at=source.updated_at,
    )
