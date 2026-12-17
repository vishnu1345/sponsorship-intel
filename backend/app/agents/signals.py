"""Discovery signal types (application-level vocabulary; extend by appending).

A signal type describes WHAT was observed. None of them implies confirmed sponsorship intent:
`sponsorship_confirmed` can only be set by a human reviewer (see app/agents/review.py)."""

SIGNAL_TYPES: dict[str, str] = {
    "product_launch": "A new product, range or service was launched or announced",
    "marketing_campaign": "A brand marketing or advertising campaign",
    "influencer_campaign": "A campaign that explicitly involves creators or influencers",
    "brand_partnership": "A partnership or collaboration between brands or with a platform",
    "funding_announcement": "A funding round, investment or acquisition",
    "market_expansion": "Entry into a new market, city, channel or category",
    "seasonal_promotion": "A seasonal or festive sale, offer or promotion",
    "public_creator_recruitment": "A public call for creators/influencers to apply or collaborate",
    "other": "Another brand event relevant to creator sponsorship research",
    # Phase 9 (appended):
    "explicit_collaboration_invitation": "The brand explicitly invites creators or partners to collaborate",
    "general_brand_news": "Brand news without a marketing or collaboration angle",
}

# Signal types that, with explicit evidence, a reviewer MAY mark as confirmed sponsorship intent.
CONFIRMABLE_SIGNAL_TYPES = frozenset({"influencer_campaign", "public_creator_recruitment",
                                      "explicit_collaboration_invitation"})
