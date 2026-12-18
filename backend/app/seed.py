"""Idempotent registry seed: `python -m app.seed` (in Compose: `docker compose exec backend python -m app.seed`).

Separate from Alembic migrations (schema + taxonomy reference data). Safe to run repeatedly:
- Records are matched by their registry identity (brands: normalized name + domain; sources:
  type + normalized URL), using the same normalization as the API.
- Missing seed records are created and marked as seed data.
- Existing SEED records are brought back in line with this file (is_active is left alone so an
  admin's enable/disable decision is preserved).
- Existing MANUAL records with the same identity are never modified (reported as skipped).
The whole run is one transaction.
"""

import sys
from collections import Counter
from dataclasses import dataclass, field

from sqlalchemy.orm import Session

from sqlalchemy import select

from app.models import Brand, BrandNiche, Niche, Source
from app.niches import check_parent, clean_keywords
from app.normalization import (
    canonical_domain,
    normalize_country_code,
    normalize_language_code,
    normalize_name,
    normalize_url,
    source_identity_url,
)
from app.registry_service import (
    brand_identity_conflict,
    find_source,
    load_terms,
    set_brand_aliases,
    set_brand_name,
    set_brand_website,
    set_source_url,
)
from app.seed_data import (
    SEED_BRAND_CONTACTS,
    SEED_CONTACTS_VERIFIED_AT,
)
from app.seed_data import SEED_BRAND_NICHES, SEED_BRANDS, SEED_NICHES, SEED_SOURCES, SeedBrand, SeedNiche, SeedSource


@dataclass
class SeedReport:
    brands: Counter = field(default_factory=Counter)
    sources: Counter = field(default_factory=Counter)
    niches: Counter = field(default_factory=Counter)
    brand_niches: Counter = field(default_factory=Counter)
    contacts: Counter = field(default_factory=Counter)

    def __str__(self) -> str:
        fmt = lambda c: ", ".join(f"{k}={c[k]}" for k in ("created", "updated", "unchanged", "skipped_manual"))  # noqa: E731
        niche_fmt = lambda c: ", ".join(f"{k}={c[k]}" for k in ("created", "unchanged", "kept_existing"))  # noqa: E731
        return (f"brands: {fmt(self.brands)}\nsources: {fmt(self.sources)}\nniches: {niche_fmt(self.niches)}\n"
                f"brand_niches: created={self.brand_niches['created']}, unchanged={self.brand_niches['unchanged']}, "
                f"skipped={self.brand_niches['skipped']}\n"
                f"brand_contacts: created={self.contacts['created']}, unchanged={self.contacts['unchanged']}, "
                f"skipped={self.contacts['skipped']}")


def _brand_snapshot(b: Brand) -> tuple:
    return (b.name, b.description, b.website, b.canonical_domain, b.country_code,
            sorted(t.key for t in b.terms), sorted(a.alias for a in b.aliases))


def _seed_brand(db: Session, data: SeedBrand) -> str:
    website = normalize_url(data["website"])
    existing = brand_identity_conflict(db, normalize_name(data["name"]), canonical_domain(website))
    if existing is not None and existing.discovery_method != "seed":
        return "skipped_manual"
    brand = existing or Brand(discovery_method="seed", is_active=True)
    before = _brand_snapshot(brand) if existing else None
    set_brand_name(brand, data["name"])
    set_brand_website(brand, website)
    brand.description = data["description"]
    brand.country_code = normalize_country_code(data["country_code"])
    brand.terms = load_terms(db, "industry", data["industries"], "industries") + load_terms(
        db, "business_model", data["business_models"], "business_models")
    set_brand_aliases(brand, data["aliases"])
    if existing is None:
        db.add(brand)
        db.flush()
        return "created"
    return "unchanged" if _brand_snapshot(brand) == before else "updated"


def _source_snapshot(s: Source) -> tuple:
    return (s.name, s.homepage_url, s.source_url, s.language, s.country_code, s.description, s.priority,
            sorted(t.key for t in s.industries), dict(s.crawl_config or {}))


def _seed_source(db: Session, data: SeedSource) -> str:
    source_url = normalize_url(data["source_url"])
    existing = find_source(db, data["source_type"], source_identity_url(source_url))
    if existing is not None and existing.origin != "seed":
        return "skipped_manual"
    source = existing or Source(origin="seed", is_active=True, source_type=data["source_type"])
    before = _source_snapshot(source) if existing else None
    source.name = data["name"]
    source.homepage_url = normalize_url(data["homepage_url"])
    set_source_url(source, source_url)
    source.language = normalize_language_code(data["language"])
    source.country_code = normalize_country_code(data["country_code"])
    source.description = data["description"]
    source.priority = data["priority"]
    source.industries = load_terms(db, "industry", data["industries"], "industries")
    if "crawl_config" in data:
        source.crawl_config = dict(data["crawl_config"])
    if existing is None:
        db.add(source)
        db.flush()
        return "created"
    return "unchanged" if _source_snapshot(source) == before else "updated"


def _seed_niche(db: Session, data: SeedNiche) -> str:
    """Niches are matched by slug. A missing niche is created; an existing one is never overwritten
    (niches have no origin column, so a seed run cannot tell an admin's edit from seed data):
    it is reported `kept_existing` when it differs from this file."""
    parent_id = db.scalar(select(Niche.id).where(Niche.slug == data["parent"])) if data["parent"] else None
    if data["parent"] and parent_id is None:
        raise ValueError(f"seed niche {data['slug']}: parent {data['parent']} not seeded before it")
    existing = db.scalar(select(Niche).where(Niche.slug == data["slug"]))
    keywords = clean_keywords(data["keywords"])
    if existing is not None:
        same = (existing.name, existing.description, list(existing.keywords), existing.parent_id) == (
            data["name"], data["description"], keywords, parent_id)
        return "unchanged" if same else "kept_existing"
    niche = Niche(name=data["name"], slug=data["slug"], description=data["description"], keywords=keywords,
                  is_active=True)
    check_parent(db, None, parent_id)
    niche.parent_id = parent_id
    db.add(niche)
    db.flush()
    return "created"


def _seed_brand_niches(db: Session, report: SeedReport) -> None:
    """Adds missing seed assignments for SEED brands only; never removes or changes existing links."""
    for brand_name, slugs in SEED_BRAND_NICHES.items():
        brand = db.scalar(select(Brand).where(Brand.normalized_name == normalize_name(brand_name),
                                              Brand.discovery_method == "seed"))
        if brand is None:
            report.brand_niches["skipped"] += len(slugs)
            continue
        for slug in slugs:
            niche_id = db.scalar(select(Niche.id).where(Niche.slug == slug))
            if niche_id is None:
                report.brand_niches["skipped"] += 1
            elif db.get(BrandNiche, (brand.id, niche_id)) is not None:
                report.brand_niches["unchanged"] += 1
            else:
                db.add(BrandNiche(brand_id=brand.id, niche_id=niche_id, assignment_method="seed"))
                db.flush()
                report.brand_niches["created"] += 1


def _seed_brand_contacts(db: Session, report: SeedReport) -> None:
    """Adds the verified public contacts of SEED brands through the contact service (same validation as the admin
    API). Existing rows (same brand, type, normalized value) are never modified, so admin edits and later
    verification records survive; nothing is deleted."""
    from datetime import datetime

    from app.contacts.service import ContactInput, DuplicateContact, create_contact

    verified_at = datetime.fromisoformat(SEED_CONTACTS_VERIFIED_AT)
    for brand_name, contacts in SEED_BRAND_CONTACTS.items():
        brand = db.scalar(select(Brand).where(Brand.normalized_name == normalize_name(brand_name),
                                              Brand.discovery_method == "seed"))
        for data in contacts:
            if brand is None:
                report.contacts["skipped"] += 1
                continue
            try:
                create_contact(db, brand.id, ContactInput(**data, verification_status="source_verified",
                                                          last_verified_at=verified_at), discovery_method="seed")
                report.contacts["created"] += 1
            except DuplicateContact:
                report.contacts["unchanged"] += 1


def run_seed(db: Session) -> SeedReport:
    report = SeedReport()
    try:
        for b in SEED_BRANDS:
            report.brands[_seed_brand(db, b)] += 1
        for s in SEED_SOURCES:
            report.sources[_seed_source(db, s)] += 1
        for n in SEED_NICHES:
            report.niches[_seed_niche(db, n)] += 1
        _seed_brand_niches(db, report)
        _seed_brand_contacts(db, report)
        db.commit()
    except Exception:
        db.rollback()
        raise
    return report


def main() -> int:
    from app.db import get_sessionmaker

    with get_sessionmaker()() as db:
        report = run_seed(db)
    print("Registry seed complete (records marked discovery_method/origin = 'seed').")
    print(report)
    return 0


if __name__ == "__main__":
    sys.exit(main())
