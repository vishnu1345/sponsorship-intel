"""Phase 15C: brand identity conflicts and conservative consolidation.

Suspected duplicates are found from normalized names, aliases and official domains, with context (shared
articles). Similarity alone never merges anything. An AUTOMATIC merge happens only when both brands have the
same verified official domain (website verification: search lead + homepage check, Phase 15A) and one name is
the other's identity prefix or an alias of it. Admins can merge manually (audited).

A merge never deletes or rewrites history: the merged brand stays (inactive, `merged_into_id` set), its name and
aliases become aliases of the target, and every existing reference (articles, events, leads, CRM, feedback)
keeps pointing at the original row. The normal pipeline then relinks mentions to the target, re-evaluates the
old brand's events (no linked evidence) and builds the target's events and leads (Phase 15B), so leads move
through the usual withdraw/upsert rules rather than by editing rows.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.brand_discovery.rules import compact, identity_base
from app.normalization import normalize_name

PREFERENCE = {"curated": 3, "website_verified": 2, "provisional": 1}


@dataclass(frozen=True)
class Conflict:
    brand_a: uuid.UUID
    brand_b: uuid.UUID
    names: tuple[str, str]
    basis: tuple[str, ...]          # name_prefix | alias | same_domain | shared_articles:<n>
    auto_mergeable: bool
    domain: str | None = None


def _key(name: str) -> str:
    return compact(identity_base(normalize_name(name)))


def pair_basis(forms_a: set[str], forms_b: set[str], domain_a: str | None, domain_b: str | None) -> list[str]:
    """Why two brands may be one organization (pure; forms are compact identity keys of names and aliases)."""
    basis = []
    if any(a.startswith(b) or b.startswith(a) for a in forms_a for b in forms_b if min(len(a), len(b)) >= 4):
        basis.append("name_prefix")
    if forms_a & forms_b:
        basis.append("alias")
    if domain_a and domain_a == domain_b:
        basis.append("same_domain")
    return basis


def auto_mergeable(basis: list[str], state_a: str, state_b: str) -> bool:
    """Strict automatic-merge rule: same verified official domain AND a name/alias relation; two curated brands
    are always left to an administrator. Name similarity alone never qualifies."""
    verified = state_a in ("website_verified", "curated") and state_b in ("website_verified", "curated")
    return "same_domain" in basis and verified and ("name_prefix" in basis or "alias" in basis) \
        and not (state_a == "curated" and state_b == "curated")


def identity_forms(names: list[str]) -> set[str]:
    return {k for k in (_key(n) for n in names) if len(k) >= 3}


def _forms(s: Session, brand_ids: list[uuid.UUID]) -> dict[uuid.UUID, set[str]]:
    out: dict[uuid.UUID, set[str]] = {b: set() for b in brand_ids}
    for bid, name in s.execute(text("SELECT id, name FROM brands WHERE id = ANY(CAST(:b AS uuid[]))"),
                               {"b": [str(b) for b in brand_ids]}):
        out[bid].add(_key(name))
    for bid, alias in s.execute(text("SELECT brand_id, alias FROM brand_aliases WHERE brand_id = ANY(CAST(:b AS uuid[]))"),
                                {"b": [str(b) for b in brand_ids]}):
        out[bid].add(_key(alias))
    return {b: {f for f in v if len(f) >= 3} for b, v in out.items()}  # same rule as identity_forms


def find_conflicts(s: Session, *, limit: int = 200) -> list[Conflict]:
    """Pairs of ACTIVE brands that may be one organization. Candidates come from shared articles or a shared
    domain; each pair is explained by its basis."""
    rows = s.execute(text("""
        WITH pairs AS (
            SELECT LEAST(a.brand_id, b.brand_id) AS x, GREATEST(a.brand_id, b.brand_id) AS y, count(*) AS shared
            FROM article_brands a JOIN article_brands b ON a.article_id = b.article_id AND a.brand_id < b.brand_id
            GROUP BY 1, 2
            UNION ALL
            SELECT LEAST(a.id, b.id), GREATEST(a.id, b.id), 0 FROM brands a JOIN brands b
              ON a.canonical_domain = b.canonical_domain AND a.id < b.id AND a.canonical_domain IS NOT NULL
        )
        SELECT p.x, p.y, max(p.shared) AS shared, bx.name AS nx, by_.name AS ny,
               bx.canonical_domain AS dx, by_.canonical_domain AS dy,
               bx.verification_state AS vx, by_.verification_state AS vy
        FROM pairs p JOIN brands bx ON bx.id = p.x JOIN brands by_ ON by_.id = p.y
        WHERE bx.is_active AND by_.is_active
        GROUP BY p.x, p.y, bx.name, by_.name, bx.canonical_domain, by_.canonical_domain, bx.verification_state,
                 by_.verification_state
        ORDER BY max(p.shared) DESC LIMIT :n
    """), {"n": limit * 5}).all()
    if not rows:
        return []
    forms = _forms(s, list({r.x for r in rows} | {r.y for r in rows}))
    out = []
    for r in rows:
        fx, fy = forms.get(r.x, set()), forms.get(r.y, set())
        basis = pair_basis(fx, fy, r.dx, r.dy)
        if not basis:
            continue
        if r.shared:
            basis.append(f"shared_articles:{r.shared}")
        auto = auto_mergeable(basis, r.vx, r.vy)
        same_domain = "same_domain" in basis
        out.append(Conflict(r.x, r.y, (r.nx, r.ny), tuple(basis), auto, r.dx if same_domain else None))
        if len(out) >= limit:
            break
    return out


def preferred_target(s: Session, a: uuid.UUID, b: uuid.UUID) -> tuple[uuid.UUID, uuid.UUID]:
    """(source, target): keep the curated / verified identity, then the one with more linked articles, then the
    shorter name (the common brand name; the fuller legal/divisional name becomes an alias); ties by id."""
    rows = {r.id: r for r in s.execute(text("""
        SELECT b.id, b.name, b.verification_state, (SELECT count(*) FROM article_brands ab WHERE ab.brand_id = b.id) AS n
        FROM brands b WHERE b.id IN (:a, :b)"""), {"a": a, "b": b})}
    ra, rb = rows[a], rows[b]
    key = lambda r: (PREFERENCE.get(r.verification_state, 0), r.n, -len(r.name), str(r.id))  # noqa: E731
    target, source = (ra, rb) if key(ra) >= key(rb) else (rb, ra)
    return source.id, target.id


class MergeError(Exception):
    pass


def merge_brands(s: Session, source_id: uuid.UUID, target_id: uuid.UUID, *, method: str, evidence: dict,
                 actor: str) -> uuid.UUID:
    """Consolidate `source` into `target` (caller commits). Raises MergeError for invalid requests."""
    if source_id == target_id:
        raise MergeError("a brand cannot be merged into itself")
    rows = {r.id: r for r in s.execute(text(
        "SELECT id, name, is_active, merged_into_id FROM brands WHERE id IN (:a, :b) FOR UPDATE"),
        {"a": source_id, "b": target_id})}
    if len(rows) != 2:
        raise MergeError("unknown brand")
    src, tgt = rows[source_id], rows[target_id]
    if src.merged_into_id is not None or not src.is_active:
        raise MergeError("the source brand is already inactive or merged")
    if tgt.merged_into_id is not None or not tgt.is_active:
        raise MergeError("the target brand is inactive or merged")
    names = [src.name] + list(s.execute(text("SELECT alias FROM brand_aliases WHERE brand_id = :b"),
                                        {"b": source_id}).scalars())
    for name in names:
        norm = normalize_name(name)
        if not norm or norm == normalize_name(tgt.name):
            continue
        s.execute(text("""INSERT INTO brand_aliases (id, brand_id, alias, normalized_alias)
                          VALUES (:id, :b, :a, :n) ON CONFLICT DO NOTHING"""),
                  {"id": uuid.uuid4(), "b": target_id, "a": name[:200], "n": norm})
    s.execute(text("UPDATE brands SET is_active = false, merged_into_id = :t, updated_at = now() WHERE id = :s"),
              {"t": target_id, "s": source_id})
    merge_id = uuid.uuid4()
    import json

    s.execute(text("""INSERT INTO brand_merges (id, source_brand_id, target_brand_id, method, evidence, actor)
                      VALUES (:id, :s, :t, :m, CAST(:e AS jsonb), :a)"""),
              {"id": merge_id, "s": source_id, "t": target_id, "m": method, "e": json.dumps(evidence), "a": actor})
    # downstream re-evaluation: the old brand's events lose their links at the next relink; flag them now
    s.execute(text("UPDATE events SET needs_evaluation = true WHERE brand_id = :s AND review_source IS DISTINCT FROM "
                   "'manual'"), {"s": source_id})
    return merge_id
