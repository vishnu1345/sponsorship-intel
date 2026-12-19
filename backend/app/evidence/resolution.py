"""Conservative brand identity resolution for multi-source evidence (MS1).

Inputs are what a source actually states: a brand NAME, optionally a DOMAIN, country and category terms. The result is
one of

  resolved    exactly one active registry brand fits AND at least one independent corroboration exists
  ambiguous   several brands fit, or one fits but something contradicts it (different domain, different country)
  unresolved  nothing in the registry fits

Rules (each reported in `basis`):
  * A name match alone is NOT enough unless the brand is curated/website-verified (a provisional brand needs a second
    corroboration: country or category agreement, or a matching domain).
  * An evidence domain that differs from the brand's known canonical domain is a CONTRADICTION: same-named but
    unrelated company websites are never attached automatically (-> ambiguous, kept as a candidate).
  * A domain match alone (no name relation) resolves only to a curated/website-verified brand.
  * A stated country that differs from the brand's country blocks resolution unless the domain matches.
Merged (inactive) brands are followed to their target. Everything ambiguous/unresolved remains an investigation
candidate; this module never creates or edits registry brands.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.brand_discovery.rules import compact, identity_base
from app.models import Brand, BrandAlias
from app.normalization import canonical_domain, normalize_name, normalize_url

TRUSTED_STATES = ("curated", "website_verified")


@dataclass(frozen=True)
class Resolution:
    status: str                                    # resolved | ambiguous | unresolved
    brand_id: uuid.UUID | None = None
    candidate_brand_ids: tuple[uuid.UUID, ...] = ()
    basis: tuple[str, ...] = ()
    subject_key: str = ""                          # stable key of the observed identity (for dedup)


def identity_key(name: str) -> str:
    return compact(identity_base(normalize_name(name)))


def domain_of(value: str | None) -> str | None:
    """Registrable-style host of a URL or bare domain (None if it is not a valid public host)."""
    if not value or not value.strip():
        return None
    raw = value.strip()
    try:
        return canonical_domain(normalize_url(raw if "://" in raw else f"https://{raw}"))
    except Exception:
        return None


def subject_key_for(name: str, domain: str | None) -> str:
    return f"name:{identity_key(name)}" + (f"|{domain}" if domain else "")


@dataclass
class _Hit:
    brand: Brand
    name_match: bool = False
    domain_match: bool = False
    domain_conflict: bool = False
    country_conflict: bool = False
    corroborations: list[str] = field(default_factory=list)


def _follow_merges(s: Session, brand: Brand) -> Brand | None:
    seen: set[uuid.UUID] = set()
    while brand.merged_into_id is not None and brand.id not in seen:
        seen.add(brand.id)
        nxt = s.get(Brand, brand.merged_into_id)
        if nxt is None:
            return None
        brand = nxt
    return brand if brand.is_active else None


def resolve_brand(s: Session, name: str, *, domain: str | None = None, country: str | None = None,
                  categories: tuple[str, ...] = ()) -> Resolution:
    key = identity_key(name)
    dom = domain_of(domain)
    skey = subject_key_for(name, dom)
    if len(key) < 3 and not dom:
        return Resolution("unresolved", basis=("name_too_short",), subject_key=skey)

    hits: dict[uuid.UUID, _Hit] = {}

    def add(brand: Brand | None, **flags) -> None:
        brand = _follow_merges(s, brand) if brand is not None else None
        if brand is None:
            return
        hit = hits.setdefault(brand.id, _Hit(brand))
        for k, v in flags.items():
            setattr(hit, k, getattr(hit, k) or v)

    norm = normalize_name(name)
    if len(key) >= 3:
        for brand in s.scalars(select(Brand).where(Brand.normalized_name == norm)):
            add(brand, name_match=True)
        for alias in s.scalars(select(BrandAlias).where(BrandAlias.normalized_alias == norm)):
            add(s.get(Brand, alias.brand_id), name_match=True)
        # identity-form match (legal suffix / punctuation variants), exact on the compact form only
        for brand in s.scalars(select(Brand).where(Brand.is_active.is_(True), Brand.normalized_name.like(f"{norm.split(' ')[0]}%"))):
            if identity_key(brand.name) == key:
                add(brand, name_match=True)
    if dom:
        for brand in s.scalars(select(Brand).where(Brand.canonical_domain == dom)):
            add(brand, domain_match=True)

    if not hits:
        return Resolution("unresolved", basis=("no_registry_match",), subject_key=skey)

    cats = {c.strip().lower() for c in categories if c and c.strip()}
    for hit in hits.values():
        b = hit.brand
        if dom and b.canonical_domain and b.canonical_domain != dom:
            hit.domain_conflict = True
        if dom and b.canonical_domain == dom:
            hit.domain_match = True
        if country and b.country_code and b.country_code.upper() != country.upper():
            hit.country_conflict = True
        elif country and b.country_code and hit.name_match:
            hit.corroborations.append("country_agrees")
        if cats and {t.key.lower() for t in b.terms} & cats:
            hit.corroborations.append("category_agrees")
        if hit.domain_match and hit.name_match:
            hit.corroborations.append("domain_and_name")

    ids = tuple(sorted(hits, key=str))
    if len(hits) > 1:
        return Resolution("ambiguous", candidate_brand_ids=ids, basis=("multiple_registry_matches",), subject_key=skey)

    hit = next(iter(hits.values()))
    b = hit.brand
    if hit.domain_conflict and not hit.domain_match:
        return Resolution("ambiguous", candidate_brand_ids=ids, basis=("same_name_different_domain",), subject_key=skey)
    if hit.country_conflict and not hit.domain_match:
        return Resolution("ambiguous", candidate_brand_ids=ids, basis=("same_name_different_country",), subject_key=skey)

    trusted = b.verification_state in TRUSTED_STATES
    if hit.domain_match and hit.name_match:
        return Resolution("resolved", b.id, ids, ("name_match", "domain_match"), skey)
    if hit.domain_match and trusted:
        return Resolution("resolved", b.id, ids, ("domain_match", "trusted_brand"), skey)
    if hit.name_match and trusted:
        return Resolution("resolved", b.id, ids, ("name_match", "trusted_brand", *hit.corroborations), skey)
    if hit.name_match and hit.corroborations:
        return Resolution("resolved", b.id, ids, ("name_match", *hit.corroborations), skey)
    return Resolution("ambiguous", candidate_brand_ids=ids,
                      basis=("name_only_untrusted_brand" if hit.name_match else "domain_only_untrusted_brand",),
                      subject_key=skey)
