"""Central, extensible contact vocabularies and the (configurable, deterministic) suitability policy.

Adding a type/department: append it here AND to the CHECK lists in app/models.py (new migration)."""

from __future__ import annotations

from dataclasses import dataclass, field

CONTACT_TYPES = {
    "email": "Email address",
    "contact_form": "Official contact form",
    "partnership_page": "Official partnership / collaboration page",
    "instagram": "Official Instagram profile",
    "linkedin": "Official LinkedIn page",
    "other_url": "Other public business contact page",
}
URL_TYPES = frozenset(CONTACT_TYPES) - {"email"}

DEPARTMENTS = {
    "influencer_partnerships": "Influencer partnerships",
    "brand_partnerships": "Brand partnerships",
    "marketing": "Marketing",
    "public_relations": "Public relations",
    "business_development": "Business development",
    "general_inquiries": "General business inquiries",
    "customer_support": "Customer support",
    "unknown": "Purpose not documented",
}

SOURCE_KINDS = {
    "official_website": "Found on the brand's official website",
    "official_partnership_page": "Published on the brand's official partnership page",
    "public_professional_profile": "Publicly documented professional contact",
    "other_public_source": "Other public source",
}

VERIFICATION_STATUSES = {
    "unverified": "Not verified: no documented observation at a public source",
    "source_verified": "Observed at the cited public source on the date shown",
    "stale": "Previously observed, but not re-checked recently: may be outdated",
    "invalid": "Known to be wrong or withdrawn",
}

# Consumer webmail domains: addresses there are treated as personal, never stored as brand contacts.
PERSONAL_EMAIL_DOMAINS = frozenset({
    "gmail.com", "googlemail.com", "yahoo.com", "yahoo.co.in", "ymail.com", "outlook.com", "hotmail.com", "live.com",
    "msn.com", "icloud.com", "me.com", "mac.com", "aol.com", "proton.me", "protonmail.com", "pm.me", "gmx.com",
    "gmx.net", "mail.com", "zoho.com", "yandex.com", "rediffmail.com", "tutanota.com",
})


@dataclass(frozen=True)
class SuitabilityPolicy:
    """Lower tier = more suitable for a sponsorship enquiry. Tiers order contacts; they are NOT probabilities."""

    department_tiers: dict[str, int] = field(default_factory=lambda: {
        "influencer_partnerships": 1, "brand_partnerships": 2, "marketing": 4, "public_relations": 5,
        "business_development": 6, "general_inquiries": 7, "customer_support": 8, "unknown": 9})
    # An official collaboration form / partnership page of undocumented or general purpose ranks as tier 3.
    collaboration_types: frozenset[str] = frozenset({"partnership_page"})
    collaboration_tier: int = 3
    verification_order: dict[str, int] = field(default_factory=lambda: {"source_verified": 0, "unverified": 1,
                                                                        "stale": 2, "invalid": 9})
    freshness_days: int = 90


DEFAULT_POLICY = SuitabilityPolicy()

TIER_LABELS = {
    1: ("Preferred", "Documented contact for influencer / creator partnerships."),
    2: ("Preferred", "Documented contact for brand partnerships and collaborations."),
    3: ("Recommended", "Official collaboration form or partnership page."),
    4: ("Suitable", "Marketing contact: may route creator collaboration requests."),
    5: ("Suitable", "Public relations contact: may route creator collaboration requests."),
    6: ("Possible", "Business development contact: not specific to creator collaborations."),
    7: ("Fallback", "General business inquiries only: your message may need to be forwarded internally."),
    8: ("Not recommended for sponsorships", "Customer support channel: intended for customer service, not "
                                             "partnership requests. Use only if nothing else is available."),
    9: ("Fallback", "Purpose not documented by the source."),
}
