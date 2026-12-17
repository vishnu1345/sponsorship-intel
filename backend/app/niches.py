"""Niche taxonomy write rules, shared by the seed, the admin API and tests.

Hierarchy rules: a niche may have one parent; it can never be its own ancestor. The application checks
this before writing (clear 422 messages) and the database refuses it anyway (CHECK for self-parent,
trigger `trg_niches_no_cycle` for longer cycles). Brand<->niche links are curated (manual or seed):
nothing here, or anywhere else, assigns niches from embedding similarity.
"""

from __future__ import annotations

import re
import unicodedata
import uuid
from collections.abc import Iterable

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import NICHE_SLUG_PATTERN, BrandNiche, Niche

MAX_DEPTH = 10
MAX_KEYWORDS = 30
_SLUG = re.compile(NICHE_SLUG_PATTERN)
_CONTROL = re.compile(r"[\x00-\x1f\x7f​-‏ -‮﻿]")


class NicheError(ValueError):
    """Invalid niche data or hierarchy (maps to 422 in the API)."""


def clean_text(value: str | None, field: str, max_len: int, *, required: bool = False) -> str | None:
    if value is None:
        if required:
            raise NicheError(f"{field} is required")
        return None
    value = " ".join(_CONTROL.sub(" ", unicodedata.normalize("NFC", value)).split())
    if not value:
        if required:
            raise NicheError(f"{field} must not be empty")
        return None
    if len(value) > max_len:
        raise NicheError(f"{field} must be at most {max_len} characters")
    return value


def validate_slug(slug: str) -> str:
    slug = slug.strip()
    if not _SLUG.fullmatch(slug) or len(slug) > 80:
        raise NicheError("slug must be lowercase letters/digits separated by single hyphens (max 80)")
    return slug


def clean_keywords(keywords: Iterable[str] | None) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for kw in keywords or ():
        kw = clean_text(kw, "keyword", 60)
        if kw and kw.casefold() not in seen:
            seen.add(kw.casefold())
            out.append(kw)
    if len(out) > MAX_KEYWORDS:
        raise NicheError(f"at most {MAX_KEYWORDS} keywords")
    return out


def ancestors(session: Session, niche_id: uuid.UUID | None) -> list[Niche]:
    """Parent first, root last. Bounded (the DB refuses cycles; the bound protects against corruption)."""
    chain: list[Niche] = []
    current = session.get(Niche, niche_id) if niche_id else None
    while current is not None and len(chain) <= MAX_DEPTH + 1:
        chain.append(current)
        current = session.get(Niche, current.parent_id) if current.parent_id else None
    return chain


def check_parent(session: Session, niche_id: uuid.UUID | None, parent_id: uuid.UUID | None) -> Niche | None:
    if parent_id is None:
        return None
    if niche_id is not None and parent_id == niche_id:
        raise NicheError("a niche cannot be its own parent")
    parent = session.get(Niche, parent_id)
    if parent is None:
        raise NicheError("parent niche not found")
    chain = ancestors(session, parent_id)
    if niche_id is not None and any(n.id == niche_id for n in chain):
        raise NicheError("this parent would create a cycle in the niche hierarchy")
    if len(chain) >= MAX_DEPTH:
        raise NicheError(f"the niche hierarchy is limited to {MAX_DEPTH} levels")
    return parent


def path_names(session: Session, niche: Niche) -> list[str]:
    """Root-to-niche names, e.g. ['Beauty and Personal Care', 'Skincare', 'Organic Skincare']."""
    return [n.name for n in reversed(ancestors(session, niche.id))]


def create_niche(session: Session, *, name: str, slug: str, description: str | None = None,
                 parent_id: uuid.UUID | None = None, keywords: Iterable[str] | None = None,
                 is_active: bool = True) -> Niche:
    slug = validate_slug(slug)
    if session.scalar(select(Niche.id).where(Niche.slug == slug)) is not None:
        raise NicheError("slug already exists")
    niche = Niche(id=uuid.uuid4(), name=clean_text(name, "name", 100, required=True), slug=slug,
                  description=clean_text(description, "description", 1000), keywords=clean_keywords(keywords),
                  is_active=is_active)
    niche.parent_id = check_parent(session, niche.id, parent_id) and parent_id
    session.add(niche)
    session.flush()
    return niche


def update_niche(session: Session, niche: Niche, changes: dict) -> Niche:
    if "name" in changes:
        niche.name = clean_text(changes["name"], "name", 100, required=True)
    if "description" in changes:
        niche.description = clean_text(changes["description"], "description", 1000)
    if "keywords" in changes:
        niche.keywords = clean_keywords(changes["keywords"])
    if "is_active" in changes:
        niche.is_active = bool(changes["is_active"])
    if "parent_id" in changes:
        check_parent(session, niche.id, changes["parent_id"])
        niche.parent_id = changes["parent_id"]
    session.flush()
    return niche


def set_brand_niches(session: Session, brand_id: uuid.UUID, niche_ids: Iterable[uuid.UUID], method: str) -> list[uuid.UUID]:
    """Replace the brand's curated niche set (manual API) with exactly `niche_ids`."""
    wanted = list(dict.fromkeys(niche_ids))
    found = set(session.scalars(select(Niche.id).where(Niche.id.in_(wanted), Niche.is_active.is_(True))))
    missing = [str(i) for i in wanted if i not in found]
    if missing:
        raise NicheError(f"unknown or inactive niche ids: {', '.join(missing)}")
    current = {bn.niche_id: bn for bn in session.scalars(select(BrandNiche).where(BrandNiche.brand_id == brand_id))}
    for niche_id, link in current.items():
        if niche_id not in found:
            session.delete(link)
    for niche_id in wanted:
        if niche_id not in current:
            session.add(BrandNiche(brand_id=brand_id, niche_id=niche_id, assignment_method=method))
    session.flush()
    return wanted
