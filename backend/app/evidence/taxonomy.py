"""Multi-source signal taxonomy (MS1). Pure data: no database access.

A signal TYPE says what was observed; its CLASS says how much it tells us about creator sponsorship:

  sponsorship_signal        the brand engages (or is reported to engage) creators: recruitment, disclosed or gifted
                            collaboration, affiliate/ambassador programs, creator-led ads, creator-reported outcomes
  indirect_indicator        hiring for influencer marketing / agency recruitment: creator budgets are plausible
  context_activity          product launches, campaigns, advertising, seasonal activity: marketing context only
  brand_discovery_candidate the brand merely surfaced (ad library, e-commerce, ...): investigate, never a signal

Only `sponsorship_signal` can ever be considered for creators, and only after an eligibility policy for the type is
validated (not part of MS1: `creator_eligibility` stays `not_evaluated`). Types extend the Phase 7/15B vocabulary
(app.agents.signals); LEGACY_TYPE_MAP translates the existing pipeline's types, and legacy types without a clear
creator-marketing meaning (funding, expansion, brand-to-brand partnership) are deliberately not mirrored.
"""

from __future__ import annotations

SIGNAL_CLASSES = ("sponsorship_signal", "indirect_indicator", "context_activity", "brand_discovery_candidate")

# type -> (class, description)
SIGNAL_TAXONOMY: dict[str, tuple[str, str]] = {
    "direct_creator_recruitment": ("sponsorship_signal", "The brand publicly invites creators to apply or collaborate"),
    "disclosed_sponsorship": ("sponsorship_signal", "A creator post discloses a paid partnership with the brand"),
    "gifted_collaboration": ("sponsorship_signal", "A creator received product or service from the brand (gifting)"),
    "affiliate_partnership": ("sponsorship_signal", "The brand runs or joins an affiliate / commission program"),
    "ambassador_program": ("sponsorship_signal", "The brand runs a creator ambassador or brand-partner program"),
    "creator_led_advertising": ("sponsorship_signal", "Advertising or campaigns featuring creators/influencers"),
    "creator_reported_outcome": ("sponsorship_signal", "A creator reports the outcome of a brand collaboration"),
    "influencer_marketing_hiring": ("indirect_indicator", "The brand hires for influencer/creator marketing roles"),
    "agency_recruitment": ("indirect_indicator", "An agency recruits creators on behalf of brands"),
    "general_advertising_activity": ("context_activity", "The brand is running paid advertising"),
    "product_launch": ("context_activity", "A new product, range or service was launched or announced"),
    "marketing_campaign": ("context_activity", "A brand marketing or advertising campaign"),
    "seasonal_activity": ("context_activity", "A seasonal or festive promotion"),
    "brand_discovery": ("brand_discovery_candidate", "A brand surfaced by a source with no creator-engagement evidence"),
}
SIGNAL_TYPES = tuple(SIGNAL_TAXONOMY)

# Existing pipeline vocabulary (app.agents.signals.SIGNAL_TYPES) -> MS1 type. Missing = not mirrored.
LEGACY_TYPE_MAP: dict[str, str] = {
    "public_creator_recruitment": "direct_creator_recruitment",
    "explicit_collaboration_invitation": "direct_creator_recruitment",
    "influencer_campaign": "creator_led_advertising",
    "marketing_campaign": "marketing_campaign",
    "product_launch": "product_launch",
    "seasonal_promotion": "seasonal_activity",
}

EVIDENCE_SOURCE_TYPES = (
    "news_article", "press_release", "brand_website", "creator_recruitment_page", "social_post", "video_content",
    "ad_library", "affiliate_page", "job_posting", "agency_page", "ecommerce_listing", "creator_report",
    "manual_research",
)
# Source types whose publisher is the brand itself (first-party statements).
FIRST_PARTY_SOURCE_TYPES = frozenset({"brand_website", "creator_recruitment_page", "affiliate_page", "job_posting"})

EVIDENCE_VERIFICATION = ("unverified", "verified", "disputed", "rejected")
SIGNAL_VERIFICATION = ("unverified", "single_source", "corroborated", "confirmed", "disputed")
EVIDENCE_QUALITIES = ("strong", "moderate", "weak")
SIGNAL_LIFECYCLES = ("observed", "active", "expired", "withdrawn", "superseded")
IDENTITY_STATUSES = ("resolved", "ambiguous", "unresolved")
COMPENSATION_TYPES = ("paid", "gifted", "barter", "affiliate_commission", "revenue_share", "unspecified", "unknown")
# How the compensation type is known. Without one of these, `paid` is never recorded.
COMPENSATION_BASES = ("explicit_statement", "disclosure_label", "creator_reported")
CREATOR_ELIGIBILITY = ("not_evaluated", "ineligible", "eligible")
EVIDENCE_ROLES = ("primary", "supporting", "contradicting")
FRESHNESS_BASES = ("published", "observed_only")
PLATFORMS = ("instagram", "youtube", "tiktok", "x", "facebook", "linkedin", "website", "other")
RELATIONSHIP_TYPES = ("sponsorship", "gifted", "affiliate", "ambassador", "other_collaboration")
REQUIREMENT_KEYS = ("min_followers", "platforms", "countries", "categories", "deliverables", "application_url")
# MS2: how a recruitment signal can currently be taken up (NULL for signals of other kinds).
AVAILABILITIES = ("active_campaign", "evergreen", "historical", "expired", "ambiguous", "withdrawn")
ADAPTER_RUN_STATUSES = ("running", "success", "partial", "failed", "skipped")


def class_of(signal_type: str) -> str:
    return SIGNAL_TAXONOMY[signal_type][0]
