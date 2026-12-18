"""Embedding inputs for creators (private) and accepted events (shared). Deterministic text from stored,
explicitly provided fields only: nothing about a creator is inferred, nothing about an event is generated.

Creator: categories with their platform category descriptions, creator-selected niches, creator keywords and the
optional content description. NOT included: display name, Instagram handle, follower count (privacy; and
irrelevant to topical fit).
Event: brand, signal type, title, description, reviewed observed facts, up to 3 supporting evidence titles.
"""

from __future__ import annotations

import uuid

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.embeddings.inputs import EntityInput, _clip
from app.matching.config import CATEGORY_DESCRIPTIONS
from app.taxonomy import CATEGORIES

CREATOR_PIPELINE = "c1"
EVENT_PIPELINE = "e1"
LABELS = {c.id: c.label for c in CATEGORIES}


def creator_inputs(s: Session, creator_ids: list[uuid.UUID] | None = None) -> list[EntityInput]:
    rows = s.execute(text("""
        SELECT cp.id, cp.categories, cp.keywords, cp.content_description,
               COALESCE((SELECT array_agg(n.name ORDER BY n.name) FROM creator_niches cn JOIN niches n ON n.id = cn.niche_id
                         WHERE cn.creator_profile_id = cp.id AND n.is_active), '{}')
        FROM creator_profiles cp JOIN users u ON u.id = cp.user_id
        WHERE u.is_active AND cp.onboarding_completed_at IS NOT NULL
          AND (CAST(:ids AS uuid[]) IS NULL OR cp.id = ANY(CAST(:ids AS uuid[])))
        ORDER BY cp.id"""), {"ids": [str(i) for i in creator_ids] if creator_ids is not None else None}).all()
    return [EntityInput(cid, creator_text(categories, keywords, description, niches))
            for cid, categories, keywords, description, niches in rows]


def creator_text(categories, keywords, description, niches) -> str:
    """The exact creator embedding text (also used by the offline evaluation, so both embed the same thing)."""
    cats = []
    for c in categories:  # creator's own order = their emphasis
        desc = CATEGORY_DESCRIPTIONS.get(c, "")
        cats.append(f"{LABELS.get(c, c)} ({desc})" if desc else LABELS.get(c, c))
    parts = [f"Creator content: {'; '.join(cats)}"]
    if niches:
        parts.append(f"Niches: {', '.join(niches)}")
    if keywords:
        parts.append(f"Keywords: {', '.join(keywords)}")
    if description and description.strip():
        parts.append(f"About: {_clip(description, 500)}")
    return ". ".join(parts)


def event_inputs(s: Session, event_ids: list[uuid.UUID] | None = None) -> list[EntityInput]:
    rows = s.execute(text("""
        SELECT e.id, b.name, e.signal_type, e.name, e.description,
               COALESCE((SELECT array_agg(c.observed_fact ORDER BY c.reviewed_at, c.id) FROM discovery_candidates c
                         WHERE c.event_id = e.id AND c.status = 'accepted'), '{}'),
               COALESCE((SELECT array_agg(t.title ORDER BY t.published_at NULLS LAST, t.title) FROM (
                    SELECT a.title, a.published_at FROM event_articles ea JOIN articles a ON a.id = ea.article_id
                    WHERE ea.event_id = e.id ORDER BY a.published_at NULLS LAST, a.id LIMIT 3) t), '{}')
        FROM events e JOIN brands b ON b.id = e.brand_id
        WHERE e.status = 'accepted' AND (CAST(:ids AS uuid[]) IS NULL OR e.id = ANY(CAST(:ids AS uuid[])))
        ORDER BY e.id"""), {"ids": [str(i) for i in event_ids] if event_ids is not None else None}).all()
    return [EntityInput(eid, event_text(brand, signal, name, description, facts, titles))
            for eid, brand, signal, name, description, facts, titles in rows]


def event_text(brand, signal, name, description, facts=(), titles=()) -> str:
    """The exact event embedding text (shared with the offline evaluation)."""
    parts = [f"Brand: {brand}", f"Signal: {(signal or 'general_brand_news').replace('_', ' ')}", f"Event: {name}"]
    if description and description.strip() and description.strip() != name:
        parts.append(_clip(description, 400))
    parts += [_clip(f, 300) for f in list(facts)[:2]]
    other_titles = [t for t in titles if t != name]
    if other_titles:
        parts.append(f"Coverage: {'; '.join(other_titles)}")
    return ". ".join(parts)
