"""What is embedded for brands and niches (articles: app.processing.embeddings.build_input).

Inputs are built only from stored, curated fields; nothing is generated or invented. A brand without a
description is embedded from its name, aliases and classifications alone. The text is deterministic
(stable ordering), so `content_hash` changes exactly when a relevant field changes, which is how stale
embeddings are detected (no triggers needed): stored input_hash != hash of the text built now.

Pipeline versions are stored on every embedding row; bump one when the input format changes so every
row of that kind becomes stale and is re-embedded by the next backfill.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.processing.embeddings import input_hash

ARTICLE_PIPELINE = "a1"  # title + "\n" + summary, cut at a token boundary to the model's limit
BRAND_PIPELINE = "b1"
NICHE_PIPELINE = "n1"
MAX_DESCRIPTION_CHARS = 600

BUSINESS_MODEL_TEXT = {  # readable phrases for embedding (labels in the DB are short)
    "d2c": "direct-to-consumer", "b2c": "business-to-consumer", "b2b": "business-to-business",
}


@dataclass(frozen=True)
class EntityInput:
    entity_id: uuid.UUID
    text: str

    def hash_for(self, model_name: str, model_revision: str) -> str:
        return input_hash(model_name, model_revision, self.text)


def _clip(value: str | None, limit: int) -> str:
    value = " ".join((value or "").split())
    return value if len(value) <= limit else value[:limit].rsplit(" ", 1)[0]


def brand_inputs(session: Session, brand_ids: list[uuid.UUID] | None = None) -> list[EntityInput]:
    """Active brands (or the given ones): name, aliases, industries, business models, curated niches,
    description."""
    rows = session.execute(text("""
        SELECT b.id, b.name, b.description,
               COALESCE((SELECT array_agg(a.alias ORDER BY a.normalized_alias) FROM brand_aliases a
                         WHERE a.brand_id = b.id), '{}') AS aliases,
               COALESCE((SELECT array_agg(t.label ORDER BY t.sort_order, t.key) FROM brand_classifications bc
                         JOIN brand_taxonomy_terms t ON t.id = bc.term_id
                         WHERE bc.brand_id = b.id AND t.classification_type = 'industry'), '{}') AS industries,
               COALESCE((SELECT array_agg(t.key ORDER BY t.sort_order, t.key) FROM brand_classifications bc
                         JOIN brand_taxonomy_terms t ON t.id = bc.term_id
                         WHERE bc.brand_id = b.id AND t.classification_type = 'business_model'), '{}') AS models,
               COALESCE((SELECT array_agg(n.name ORDER BY n.name) FROM brand_niches bn
                         JOIN niches n ON n.id = bn.niche_id WHERE bn.brand_id = b.id AND n.is_active), '{}') AS niches
        FROM brands b
        WHERE b.is_active AND (CAST(:ids AS uuid[]) IS NULL OR b.id = ANY(CAST(:ids AS uuid[])))
        ORDER BY b.id
    """), {"ids": [str(i) for i in brand_ids] if brand_ids is not None else None}).all()
    out = []
    for brand_id, name, description, aliases, industries, models, niches in rows:
        parts = [f"Brand: {name}"]
        if aliases:
            parts.append(f"Also known as: {', '.join(aliases)}")
        if industries:
            parts.append(f"Industry: {', '.join(industries)}")
        if models:
            parts.append(f"Business model: {', '.join(BUSINESS_MODEL_TEXT.get(m, m) for m in models)}")
        if niches:
            parts.append(f"Niches: {', '.join(niches)}")
        if description and description.strip():
            parts.append(f"Description: {_clip(description, MAX_DESCRIPTION_CHARS)}")
        out.append(EntityInput(brand_id, ". ".join(parts)))
    return out


def niche_inputs(session: Session, niche_ids: list[uuid.UUID] | None = None) -> list[EntityInput]:
    """Active niches: taxonomy path (root > ... > niche), description, keywords."""
    rows = session.execute(text("""
        WITH RECURSIVE paths(id, path, depth) AS (
            SELECT id, ARRAY[name], 1 FROM niches WHERE parent_id IS NULL
            UNION ALL
            SELECT n.id, p.path || n.name, p.depth + 1 FROM niches n JOIN paths p ON n.parent_id = p.id
            WHERE p.depth < 20
        )
        SELECT n.id, p.path, n.description, n.keywords
        FROM niches n JOIN paths p ON p.id = n.id
        WHERE n.is_active AND (CAST(:ids AS uuid[]) IS NULL OR n.id = ANY(CAST(:ids AS uuid[])))
        ORDER BY n.id
    """), {"ids": [str(i) for i in niche_ids] if niche_ids is not None else None}).all()
    out = []
    for niche_id, path, description, keywords in rows:
        parts = [" > ".join(path)]
        if description:
            parts.append(_clip(description, MAX_DESCRIPTION_CHARS))
        if keywords:
            parts.append(f"Related terms: {', '.join(keywords)}")
        out.append(EntityInput(niche_id, ". ".join(parts)))
    return out
