"""How a lead is presented to creators (backend-authoritative; the frontend only renders these values).

opportunity_kind:
  explicit_collaboration  a reviewer confirmed from the evidence that the brand is seeking creator collaboration
  open_call               the source text explicitly invites creators to apply/join (detected automatically from a
                          verbatim quote; NOT reviewer-confirmed)
  potential               a marketing signal that MAY involve creators (inferred, not confirmed)
  brand_intelligence      general business news (funding, expansion, other): context, not a creator signal
"""

POTENTIAL_SIGNALS = frozenset({"public_creator_recruitment", "explicit_collaboration_invitation", "influencer_campaign",
                               "marketing_campaign", "product_launch", "seasonal_promotion", "brand_partnership"})


def opportunity_kind(signal_type: str | None, collaboration_confirmed: bool, open_call: bool = False) -> str:
    if collaboration_confirmed:
        return "explicit_collaboration"
    if open_call:
        return "open_call"
    return "potential" if signal_type in POTENTIAL_SIGNALS else "brand_intelligence"
