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

from app.models import Brand, Source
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
from app.seed_data import SEED_BRANDS, SEED_SOURCES, SeedBrand, SeedSource


@dataclass
class SeedReport:
    brands: Counter = field(default_factory=Counter)
    sources: Counter = field(default_factory=Counter)

    def __str__(self) -> str:
        fmt = lambda c: ", ".join(f"{k}={c[k]}" for k in ("created", "updated", "unchanged", "skipped_manual"))  # noqa: E731
        return f"brands: {fmt(self.brands)}\nsources: {fmt(self.sources)}"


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
            sorted(t.key for t in s.industries))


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
    if existing is None:
        db.add(source)
        db.flush()
        return "created"
    return "unchanged" if _source_snapshot(source) == before else "updated"


def run_seed(db: Session) -> SeedReport:
    report = SeedReport()
    try:
        for b in SEED_BRANDS:
            report.brands[_seed_brand(db, b)] += 1
        for s in SEED_SOURCES:
            report.sources[_seed_source(db, s)] += 1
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
