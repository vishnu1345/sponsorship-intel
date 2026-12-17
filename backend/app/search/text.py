"""Keyword query helpers shared by the search service and the discovery agent."""

from __future__ import annotations

import re

from app.normalization import normalize_name

_WORD = re.compile(r"[^\W_]+", re.UNICODE)
MAX_QUERY_WORDS = 10

# Full-text configurations. Articles: 'english' (stemming: "promotions" matches "promotion"); this is the
# expression of the GIN index ix_articles_fts (migration 0006). Brands and niches: 'simple' (no stemming, no
# stop words): names are proper nouns and often not English. Neither configuration stems Hindi; Devanagari
# words are matched as whole lower-cased tokens.
ARTICLE_TSV = "to_tsvector('english'::regconfig, (a.title || ' '::text) || COALESCE(a.summary, ''::text))"
BRAND_TSV = "to_tsvector('simple'::regconfig, (b.name || ' '::text) || COALESCE(b.description, ''::text))"
NICHE_TSV = ("to_tsvector('simple'::regconfig, n.name || ' ' || COALESCE(n.description, '') || ' ' || "
             "array_to_string(n.keywords, ' '))")


def query_words(query: str) -> list[str]:
    return [w for w in _WORD.findall(query.casefold()) if len(w) > 1][:MAX_QUERY_WORDS]


def or_query(query: str) -> str | None:
    """`websearch_to_tsquery` input where ANY word may match (ranking rewards documents matching more)."""
    words = query_words(query)
    return " or ".join(words) if words else None


def exact_key(query: str) -> str:
    """Registry normalization (same as brand names/aliases): `boAt` -> `boat`, `H&M` -> `h and m`."""
    return normalize_name(query)
