"""Centralized, versioned scoring configuration (Phase 9).

Every number here is an EXPERIMENTAL HEURISTIC DEFAULT chosen by hand, not a value fitted to outcome data: the
scores rank opportunities for a creator and are not probabilities of sponsorship, collaboration or revenue.

Versioning: SCORING_VERSION names the configuration. `fingerprint()` hashes the full configuration; the test
suite pins the fingerprint of each released version, so changing any weight without bumping SCORING_VERSION
fails CI. Leads and event intent scores store the version they were computed with.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass, field

SCORING_VERSION = "m15.3"  # m15.1: inferred industries/niches weigh less (15B); m15.2: audience fit, rationale (15C);
#                            m15.3: structured persisted rationale (15D; scores unchanged)

# ---------------------------------------------------------------------------------------------- signals
# Base intent per signal type (0-100): strength of the OBSERVABLE marketing / creator-collaboration signal.
SIGNAL_INTENT_WEIGHTS: dict[str, float] = {
    "public_creator_recruitment": 95,
    "explicit_collaboration_invitation": 90,
    "influencer_campaign": 80,
    "marketing_campaign": 70,
    "product_launch": 60,
    "seasonal_promotion": 55,
    "brand_partnership": 50,
    "market_expansion": 45,
    "funding_announcement": 35,
    "general_brand_news": 10,
    "other": 10,  # Phase 7 vocabulary: scored as general brand news
}

# Freshness half-lives in days (freshness = 100 * 2 ** (-age_days / half_life)).
SIGNAL_HALF_LIFE_DAYS: dict[str, float] = {
    "public_creator_recruitment": 7,
    "explicit_collaboration_invitation": 7,
    "seasonal_promotion": 7,
    "influencer_campaign": 14,
    "marketing_campaign": 14,
    "product_launch": 21,
    "brand_partnership": 21,
    "market_expansion": 30,
    "funding_announcement": 45,
    "general_brand_news": 10,
    "other": 10,
}
DEFAULT_HALF_LIFE_DAYS = 14.0  # any signal type not listed above

SIGNAL_PHRASES: dict[str, str] = {  # deterministic explanation text
    "public_creator_recruitment": "is publicly recruiting creators",
    "explicit_collaboration_invitation": "is inviting creators or partners to collaborate",
    "influencer_campaign": "is running an influencer campaign",
    "marketing_campaign": "announced a marketing campaign",
    "product_launch": "announced a product launch",
    "seasonal_promotion": "is running a seasonal promotion",
    "brand_partnership": "announced a brand partnership",
    "market_expansion": "announced a market expansion",
    "funding_announcement": "announced funding",
    "general_brand_news": "was in the news",
    "other": "was in the news",
}

# ------------------------------------------------------------------------- creator -> brand industry map
# Creator category ids (app/taxonomy.py) -> brand industry keys (brand_taxonomy_terms) with weights in [0, 1].
# 1.0 = the category's core industry; 0.6-0.8 = commonly sponsored adjacent industry; 0.3-0.5 = occasional fit.
CATEGORY_INDUSTRY_MAP: dict[str, dict[str, float]] = {
    "beauty": {"beauty_personal_care": 1.0, "fashion_apparel": 0.6, "health_wellness": 0.6},
    "fashion": {"fashion_apparel": 1.0, "beauty_personal_care": 0.6, "home_lifestyle": 0.4},
    "technology": {"consumer_electronics": 1.0, "technology_software": 1.0, "entertainment": 0.4,
                   "education": 0.3},
    "gaming": {"entertainment": 0.8, "consumer_electronics": 0.8, "technology_software": 0.7},
    "fitness": {"fitness_sports": 1.0, "health_wellness": 0.9, "food_beverage": 0.5, "fashion_apparel": 0.4},
    "health_wellness": {"health_wellness": 1.0, "fitness_sports": 0.7, "food_beverage": 0.6,
                        "beauty_personal_care": 0.5},
    "sports": {"fitness_sports": 1.0, "health_wellness": 0.6, "fashion_apparel": 0.4, "food_beverage": 0.4},
    "finance": {"finance_fintech": 1.0, "technology_software": 0.4, "education": 0.4},
    "education": {"education": 1.0, "technology_software": 0.6},
    "food": {"food_beverage": 1.0, "home_lifestyle": 0.5, "health_wellness": 0.4, "travel_hospitality": 0.3},
    "travel": {"travel_hospitality": 1.0, "fashion_apparel": 0.4, "consumer_electronics": 0.4, "automotive": 0.4},
    "lifestyle": {"home_lifestyle": 0.8, "fashion_apparel": 0.7, "beauty_personal_care": 0.7, "food_beverage": 0.6,
                  "travel_hospitality": 0.6, "health_wellness": 0.5, "consumer_electronics": 0.5},
    "entertainment": {"entertainment": 1.0, "consumer_electronics": 0.4, "food_beverage": 0.3},
    "automotive": {"automotive": 1.0, "consumer_electronics": 0.4},
    "photography": {"consumer_electronics": 0.9, "travel_hospitality": 0.5},
    "parenting": {"home_lifestyle": 0.8, "health_wellness": 0.6, "food_beverage": 0.5, "education": 0.5,
                  "beauty_personal_care": 0.4},
    "other": {},
}

# Short, platform-authored description of each creator category, embedded with the creator's own fields so a
# profile with categories only still has text to embed. Describes the CATEGORY, never the creator.
CATEGORY_DESCRIPTIONS: dict[str, str] = {
    "technology": "gadgets, smartphones, software and tech reviews",
    "fashion": "clothing, style and outfits",
    "beauty": "makeup, skincare and haircare",
    "fitness": "workouts, gym training and exercise",
    "gaming": "video games, mobile gaming and esports",
    "finance": "personal finance, investing and money",
    "education": "learning, courses and study tips",
    "food": "food, recipes, cooking and restaurants",
    "travel": "travel, destinations and hotels",
    "lifestyle": "everyday life, home and personal routines",
    "entertainment": "movies, music, comedy and pop culture",
    "automotive": "cars, bikes and vehicles",
    "sports": "sports, athletes and matches",
    "photography": "photography, cameras and editing",
    "parenting": "parenting, kids and family life",
    "health_wellness": "health, wellness, nutrition and mental wellbeing",
    "other": "",
}


@dataclass(frozen=True)
class IntentAdjustments:
    """Additive evidence-quality adjustments to the base signal weight (documented in CLAUDE.md)."""
    snippet_only: float = -20.0              # only search-result snippets, no stored article or fetched page
    indirect_brand_mention: float = -5.0     # the brand is named in no evidence title (summary / body only)
    primary_source: float = 5.0              # evidence from the brand's own site or a press-release source
    independent_corroboration: float = 5.0   # >= 2 independent publishers (flat: never per article)
    confirmed_creator_collaboration: float = 10.0  # reviewer-confirmed explicit creator collaboration
    unresolved_information: float = -20.0    # reviewer flagged contradictory / unresolved information
    single_source: float = 0.0               # one publisher only (no adjustment; recorded as a caveat)


@dataclass(frozen=True)
class CompatibilityConfig:
    category_weight: float = 0.35
    semantic_weight: float = 0.45
    niche_keyword_weight: float = 0.20
    # semantic = event_share * cos(creator, event) + (1 - event_share) * cos(creator, brand)
    event_similarity_share: float = 0.6
    # bounded linear transformation of cosine to 0-100: <= low -> 0, >= high -> 100
    cosine_low: float = 0.10
    cosine_high: float = 0.60
    niche_exact: float = 1.0          # creator-selected niche == brand niche
    niche_hierarchical: float = 0.6   # one is an ancestor of the other in the taxonomy
    keyword_saturation: int = 3       # matching this many distinct creator keywords gives the full keyword score
    inferred_industry_factor: float = 0.6  # Phase 15B: automatically inferred industry -> mapping weight x this
    # Phase 15C: an opportunity needs a SPECIFIC reason for this creator, not only a broad category overlap:
    # a niche/keyword match, semantic relevance >= this (0-100 scale), or a curated (not inferred) industry
    # mapped to the creator's category with weight >= rationale_min_category_weight.
    rationale_min_semantic: float = 45.0
    rationale_min_category_weight: float = 0.8


@dataclass(frozen=True)
class RankingConfig:
    intent_weight: float = 0.40
    compatibility_weight: float = 0.45
    freshness_weight: float = 0.15
    min_intent: float = 30.0
    min_compatibility: float = 40.0
    min_freshness: float = 5.0        # below this (~4.3 half-lives old) an opportunity is no longer actionable
    future_tolerance_hours: float = 24.0  # a fallback date later than now + this is invalid
    tier_high: float = 70.0
    tier_medium: float = 50.0


@dataclass(frozen=True)
class RetrievalConfig:
    candidate_limit: int = 100
    semantic_event_pool: int = 50
    semantic_brand_pool: int = 20
    taxonomy_min_weight: float = 0.5


@dataclass(frozen=True)
class NotificationConfig:
    cooldown_days: float = 14.0
    min_score: float = 50.0


@dataclass(frozen=True)
class ScoringConfig:
    version: str = SCORING_VERSION
    signal_intent_weights: dict[str, float] = field(default_factory=lambda: dict(SIGNAL_INTENT_WEIGHTS))
    signal_half_life_days: dict[str, float] = field(default_factory=lambda: dict(SIGNAL_HALF_LIFE_DAYS))
    default_half_life_days: float = DEFAULT_HALF_LIFE_DAYS
    category_industry_map: dict[str, dict[str, float]] = field(default_factory=lambda: {
        k: dict(v) for k, v in CATEGORY_INDUSTRY_MAP.items()})
    intent: IntentAdjustments = field(default_factory=IntentAdjustments)
    compatibility: CompatibilityConfig = field(default_factory=CompatibilityConfig)
    ranking: RankingConfig = field(default_factory=RankingConfig)
    retrieval: RetrievalConfig = field(default_factory=RetrievalConfig)
    notification: NotificationConfig = field(default_factory=NotificationConfig)

    def __post_init__(self) -> None:
        validate(self)

    def fingerprint(self) -> str:
        payload = json.dumps(asdict(self), sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(payload.encode()).hexdigest()[:16]

    def half_life(self, signal_type: str) -> float:
        return self.signal_half_life_days.get(signal_type, self.default_half_life_days)


def _close(a: float, b: float) -> bool:
    return abs(a - b) < 1e-9


def validate(cfg: ScoringConfig) -> None:
    r, c = cfg.ranking, cfg.compatibility
    for name, weights in (("ranking", (r.intent_weight, r.compatibility_weight, r.freshness_weight)),
                          ("compatibility", (c.category_weight, c.semantic_weight, c.niche_keyword_weight))):
        if any(w < 0 for w in weights) or not _close(sum(weights), 1.0):
            raise ValueError(f"{name} weights must be nonnegative and sum to 1 (got {weights})")
    if not 0 <= c.event_similarity_share <= 1:
        raise ValueError("event_similarity_share must be in [0, 1]")
    if not 0 <= c.rationale_min_semantic <= 100 or not 0 <= c.rationale_min_category_weight <= 1:
        raise ValueError("rationale thresholds out of range")
    if not 0 <= c.inferred_industry_factor <= 1:
        raise ValueError("inferred_industry_factor must be in [0, 1]")
    if not -1 <= c.cosine_low < c.cosine_high <= 1:
        raise ValueError("cosine_low < cosine_high, both in [-1, 1]")
    for key, w in cfg.signal_intent_weights.items():
        if not 0 <= w <= 100:
            raise ValueError(f"signal weight {key} must be in [0, 100]")
    if any(h <= 0 for h in cfg.signal_half_life_days.values()) or cfg.default_half_life_days <= 0:
        raise ValueError("half-lives must be positive")
    for cat, mapping in cfg.category_industry_map.items():
        if any(not 0 <= w <= 1 for w in mapping.values()):
            raise ValueError(f"category mapping weights for {cat} must be in [0, 1]")
    if not (0 <= r.min_intent <= 100 and 0 <= r.min_compatibility <= 100 and r.tier_medium <= r.tier_high):
        raise ValueError("invalid thresholds")
    if cfg.retrieval.candidate_limit < 1 or cfg.notification.cooldown_days < 0:
        raise ValueError("invalid retrieval / notification settings")


DEFAULT_CONFIG = ScoringConfig()
