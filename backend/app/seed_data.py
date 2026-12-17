"""Example registry seed data (SEED records: brands.discovery_method='seed', sources.origin='seed').

Verification notes (checked 2026-12-17 with a single manual HTTP GET each, not by the app):
- The Hindu business RSS  https://www.thehindu.com/business/feeder/default.rss -> 200 application/xml, RSS 2.0.
- Social Samosa RSS       https://www.socialsamosa.com/rss                      -> 200 application/xml, RSS 2.0.
- Financial Express: /feed/ and /rss returned 410 Gone; /business/feed/ redirected to an HTML page.
  No working feed could be verified, so it is registered as `news_website` with its homepage.
- mamaearth.in and boat-lifestyle.com returned 200. zivame.com returned 403 to the automated
  check (bot protection); the official domain is recorded from public information.
Feed URLs and websites change: re-verify before a crawler relies on them.
Descriptions are short neutral summaries written for this registry, not copied from the brands.
"""

from typing import Final, TypedDict


class SeedBrand(TypedDict):
    name: str
    description: str
    website: str
    country_code: str
    industries: list[str]
    business_models: list[str]
    aliases: list[str]


class SeedSource(TypedDict):
    name: str
    homepage_url: str
    source_type: str
    source_url: str
    language: str
    country_code: str
    description: str
    priority: int
    industries: list[str]


SEED_BRANDS: Final[list[SeedBrand]] = [
    {
        "name": "Mamaearth",
        "description": "Indian personal care brand selling skincare, haircare and baby care products, "
        "primarily direct to consumers online.",
        "website": "https://mamaearth.in/",
        "country_code": "IN",
        "industries": ["beauty_personal_care"],
        "business_models": ["d2c", "b2c"],
        "aliases": ["Mama Earth"],
    },
    {
        "name": "boAt",
        "description": "Indian consumer electronics brand known for audio products such as earphones, "
        "headphones and speakers, and for wearables.",
        "website": "https://www.boat-lifestyle.com/",
        "country_code": "IN",
        "industries": ["consumer_electronics"],
        "business_models": ["d2c", "b2c"],
        "aliases": ["boAt Lifestyle"],
    },
    {
        "name": "Zivame",
        "description": "Indian lingerie and intimate wear brand that sells through its own online store.",
        "website": "https://www.zivame.com/",
        "country_code": "IN",
        "industries": ["fashion_apparel"],
        "business_models": ["ecommerce", "d2c", "b2c"],
        "aliases": [],
    },
]

SEED_SOURCES: Final[list[SeedSource]] = [
    {
        "name": "The Hindu: Business",
        "homepage_url": "https://www.thehindu.com/",
        "source_type": "rss",
        "source_url": "https://www.thehindu.com/business/feeder/default.rss",
        "language": "en",
        "country_code": "IN",
        "description": "Business section RSS feed of The Hindu (verified RSS 2.0 on 2026-12-17).",
        "priority": 60,
        "industries": [],
    },
    {
        "name": "Financial Express",
        "homepage_url": "https://www.financialexpress.com/",
        "source_type": "news_website",
        "source_url": "https://www.financialexpress.com/",
        "language": "en",
        "country_code": "IN",
        "description": "Business news website. Registered by homepage because no RSS feed could be "
        "verified (feed URLs returned 410 Gone on 2026-12-17).",
        "priority": 50,
        "industries": [],
    },
    {
        "name": "Social Samosa",
        "homepage_url": "https://www.socialsamosa.com/",
        "source_type": "rss",
        "source_url": "https://www.socialsamosa.com/rss",
        "language": "en",
        "country_code": "IN",
        "description": "Indian marketing, advertising and social media news site; RSS feed verified "
        "(RSS 2.0) on 2026-12-17. Frequently covers brand campaigns.",
        "priority": 70,
        "industries": ["entertainment"],
    },
]
