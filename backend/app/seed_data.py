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


class SeedSource(TypedDict, total=False):
    name: str
    homepage_url: str
    source_type: str
    source_url: str
    language: str
    country_code: str
    description: str
    priority: int
    industries: list[str]
    crawl_config: dict  # Phase 15C: optional per-source crawl options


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

# Phase 15C sources: each was fetched once through the SSRF-safe crawler with its robots.txt checked (2026-12-18).
# Operators should still review each publisher's terms before enabling large crawls.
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
        "source_type": "sitemap",
        "source_url": "https://www.financialexpress.com/news-sitemap.xml",
        "language": "en",
        "country_code": "IN",
        "description": "Google News sitemap of Financial Express (listed in robots.txt; RSS feeds return 410 Gone, "
        "verified 2026-12-18).",
        "priority": 50,
        "industries": [],
        "crawl_config": {"max_items": 40, "fetch_full_text": True},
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
    {
        "name": "afaqs!",
        "homepage_url": "https://www.afaqs.com/",
        "source_type": "sitemap",
        "source_url": "https://www.afaqs.com/news-sitemap.xml",
        "language": "en",
        "country_code": "IN",
        "description": "Indian marketing and advertising news; Google News sitemap listed in robots.txt (no RSS feed).",
        "priority": 70,
        "industries": [],
        "crawl_config": {"max_items": 30, "fetch_full_text": True},
    },
    {
        "name": "exchange4media",
        "homepage_url": "https://www.exchange4media.com/",
        "source_type": "sitemap",
        "source_url": "https://www.exchange4media.com/news-photo/rss/google-news-sitemap.xml",
        "language": "en",
        "country_code": "IN",
        "description": "Indian media, marketing and advertising news; Google News sitemap listed in robots.txt.",
        "priority": 70,
        "industries": [],
        "crawl_config": {"max_items": 30, "fetch_full_text": True},
    },
    {
        "name": "ET BrandEquity",
        "homepage_url": "https://brandequity.economictimes.indiatimes.com/",
        "source_type": "rss",
        "source_url": "https://brandequity.economictimes.indiatimes.com/rss/topstories",
        "language": "en",
        "country_code": "IN",
        "description": "Economic Times marketing and brand news, top stories RSS 2.0.",
        "priority": 70,
        "industries": [],
    },
    {
        "name": "Inc42",
        "homepage_url": "https://inc42.com/",
        "source_type": "rss",
        "source_url": "https://inc42.com/feed/",
        "language": "en",
        "country_code": "IN",
        "description": "Indian startup and D2C business news, RSS 2.0.",
        "priority": 55,
        "industries": [],
    },
    {
        "name": "YourStory",
        "homepage_url": "https://yourstory.com/",
        "source_type": "rss",
        "source_url": "https://yourstory.com/feed",
        "language": "en",
        "country_code": "IN",
        "description": "Indian startup and brand news, RSS 2.0.",
        "priority": 55,
        "industries": [],
    },
    {
        "name": "Mint: Companies",
        "homepage_url": "https://www.livemint.com/",
        "source_type": "rss",
        "source_url": "https://www.livemint.com/rss/companies",
        "language": "en",
        "country_code": "IN",
        "description": "Mint companies section RSS 2.0.",
        "priority": 50,
        "industries": [],
    },
    {
        "name": "MediaNama",
        "homepage_url": "https://www.medianama.com/",
        "source_type": "rss",
        "source_url": "https://www.medianama.com/feed/",
        "language": "en",
        "country_code": "IN",
        "description": "Indian digital media and technology policy news, RSS 2.0.",
        "priority": 40,
        "industries": [],
    },
]


# --- Phase 8: niche taxonomy ------------------------------------------------------------------
# Fine-grained niches (hierarchical). NOT creator content categories (app/taxonomy.py), NOT brand
# industries or business models (brand_taxonomy_terms: e.g. D2C is a business model, never a niche),
# and NOT seasonal/cultural contexts: Diwali, Holi or regional festivals are time-bound contexts that
# search handles through query words, never permanent niches. Descriptions and keywords were written for
# this taxonomy. A few Hindi keywords are included where they are common search terms.

class SeedNiche(TypedDict):
    slug: str
    name: str
    parent: str | None
    description: str
    keywords: list[str]


SEED_NICHES: Final[list[SeedNiche]] = [
    {"slug": "beauty-personal-care", "name": "Beauty and Personal Care", "parent": None,
     "description": "Products and content about skin, hair, cosmetics, grooming and personal hygiene.",
     "keywords": ["beauty", "personal care", "grooming", "cosmetics", "सौंदर्य"]},
    {"slug": "skincare", "name": "Skincare", "parent": "beauty-personal-care",
     "description": "Face and body skin care routines and products such as cleansers, serums, moisturisers and sunscreen.",
     "keywords": ["skin care", "serum", "moisturiser", "sunscreen", "face wash", "त्वचा की देखभाल"]},
    {"slug": "organic-skincare", "name": "Organic Skincare", "parent": "skincare",
     "description": "Skincare made with organic, natural or plant-based ingredients and marketed as free of harsh chemicals.",
     "keywords": ["organic", "natural skincare", "toxin-free", "plant-based skincare", "ayurvedic skincare", "clean beauty"]},
    {"slug": "acne-care", "name": "Acne Care", "parent": "skincare",
     "description": "Treatments and routines for acne, pimples, breakouts and oily skin.",
     "keywords": ["acne", "pimples", "breakouts", "salicylic acid", "oily skin"]},
    {"slug": "luxury-skincare", "name": "Luxury Skincare", "parent": "skincare",
     "description": "Premium and prestige skincare products and brands.",
     "keywords": ["luxury skincare", "premium skincare", "prestige beauty"]},
    {"slug": "haircare", "name": "Haircare", "parent": "beauty-personal-care",
     "description": "Shampoos, conditioners, hair oils, treatments and hair styling.",
     "keywords": ["hair care", "shampoo", "hair oil", "conditioner", "hair fall", "बालों की देखभाल"]},
    {"slug": "makeup", "name": "Makeup", "parent": "beauty-personal-care",
     "description": "Colour cosmetics such as foundation, lipstick, eyeliner and makeup tutorials.",
     "keywords": ["makeup", "lipstick", "foundation", "eyeliner", "cosmetics", "मेकअप"]},
    {"slug": "technology", "name": "Technology", "parent": None,
     "description": "Consumer technology, gadgets, software and gaming.",
     "keywords": ["tech", "gadgets", "technology", "तकनीक"]},
    {"slug": "consumer-electronics", "name": "Consumer Electronics", "parent": "technology",
     "description": "Smartphones, laptops, televisions, audio devices, wearables and other personal electronics.",
     "keywords": ["electronics", "smartphone", "laptop", "gadget review", "unboxing"]},
    {"slug": "audio-wearables", "name": "Audio and Wearables", "parent": "consumer-electronics",
     "description": "Earphones, wireless headphones, speakers, smartwatches and fitness bands.",
     "keywords": ["earbuds", "wireless headphones", "TWS", "speakers", "smartwatch", "हेडफोन"]},
    {"slug": "gaming", "name": "Gaming", "parent": "technology",
     "description": "Video games, esports, game streaming and gaming culture.",
     "keywords": ["gaming", "esports", "gamer", "game streaming", "गेमिंग"]},
    {"slug": "mobile-gaming", "name": "Mobile Gaming", "parent": "gaming",
     "description": "Games played on smartphones and tablets, including mobile esports titles.",
     "keywords": ["mobile games", "BGMI", "smartphone gaming", "mobile esports"]},
    {"slug": "pc-gaming", "name": "PC Gaming", "parent": "gaming",
     "description": "Games played on personal computers, gaming PCs and builds.",
     "keywords": ["PC games", "gaming PC", "Steam", "PC build"]},
    {"slug": "gaming-accessories", "name": "Gaming Accessories", "parent": "gaming",
     "description": "Controllers, gaming headsets, keyboards, mice and other gaming peripherals.",
     "keywords": ["gaming headset", "controller", "gaming mouse", "mechanical keyboard", "peripherals"]},
    {"slug": "fitness-wellness", "name": "Fitness and Wellness", "parent": None,
     "description": "Exercise, physical fitness, nutrition and overall wellbeing.",
     "keywords": ["fitness", "wellness", "workout", "health", "फिटनेस"]},
    {"slug": "nutrition", "name": "Nutrition", "parent": "fitness-wellness",
     "description": "Diet, healthy eating and nutritional guidance.",
     "keywords": ["nutrition", "diet", "healthy eating", "protein", "पोषण"]},
    {"slug": "sports-supplements", "name": "Sports Supplements", "parent": "fitness-wellness",
     "description": "Protein powders, pre-workouts, creatine and other supplements for training.",
     "keywords": ["whey protein", "supplements", "creatine", "pre-workout"]},
    {"slug": "home-fitness", "name": "Home Fitness", "parent": "fitness-wellness",
     "description": "Workouts and equipment for exercising at home.",
     "keywords": ["home workout", "yoga at home", "dumbbells", "home gym"]},
    {"slug": "fashion", "name": "Fashion", "parent": None,
     "description": "Clothing, footwear, accessories and style.",
     "keywords": ["fashion", "style", "apparel", "clothing", "फैशन"]},
    {"slug": "streetwear", "name": "Streetwear", "parent": "fashion",
     "description": "Casual urban fashion such as sneakers, hoodies and graphic tees.",
     "keywords": ["streetwear", "sneakers", "hoodies", "urban fashion"]},
    {"slug": "sustainable-fashion", "name": "Sustainable Fashion", "parent": "fashion",
     "description": "Clothing made or sold with lower environmental impact: organic fabrics, recycling, thrift and slow fashion.",
     "keywords": ["sustainable fashion", "eco-friendly clothing", "slow fashion", "thrift", "upcycled"]},
    {"slug": "lingerie-innerwear", "name": "Lingerie and Innerwear", "parent": "fashion",
     "description": "Lingerie, innerwear, sleepwear and loungewear.",
     "keywords": ["lingerie", "innerwear", "bras", "loungewear", "sleepwear"]},
    {"slug": "food-beverage", "name": "Food and Beverage", "parent": None,
     "description": "Food, drinks, recipes and eating out.",
     "keywords": ["food", "beverages", "recipes", "snacks", "खाना"]},
    {"slug": "healthy-snacks", "name": "Healthy Snacks", "parent": "food-beverage",
     "description": "Snacks positioned as healthier: high protein, low sugar, baked, millet-based.",
     "keywords": ["healthy snacks", "protein bars", "millet snacks", "low sugar"]},
    {"slug": "plant-based-food", "name": "Plant-Based Food", "parent": "food-beverage",
     "description": "Vegan and plant-based food and dairy or meat alternatives.",
     "keywords": ["plant-based", "vegan", "plant protein", "dairy-free", "mock meat"]},
    {"slug": "finance", "name": "Finance", "parent": None,
     "description": "Money, banking, investing and financial products.",
     "keywords": ["finance", "money", "banking", "fintech", "वित्त"]},
    {"slug": "personal-finance", "name": "Personal Finance", "parent": "finance",
     "description": "Budgeting, saving, credit cards, loans, insurance and tax planning for individuals.",
     "keywords": ["personal finance", "budgeting", "savings", "credit card", "tax saving"]},
    {"slug": "investing", "name": "Investing", "parent": "finance",
     "description": "Stocks, mutual funds, SIPs and other investments.",
     "keywords": ["investing", "stock market", "mutual funds", "SIP", "निवेश"]},
]

# Curated brand -> niche assignments for the seed brands, from their registry descriptions above.
SEED_BRAND_NICHES: Final[dict[str, list[str]]] = {
    "Mamaearth": ["skincare", "haircare"],
    "boAt": ["audio-wearables"],
    "Zivame": ["lingerie-innerwear"],
}

# Phase 10: public brand contacts, ONLY where the source could actually be checked. Verified by one manual request
# each on 2026-12-18 (the application itself fetched nothing). No address was guessed or derived from a pattern.
#   Mamaearth: https://mamaearth.in/ links its Instagram and LinkedIn pages in the footer and declares
#     support@mamaearth.in as its "customer service" contactPoint in the page's schema.org data; the site's
#     "Contact" link leads to the support portal https://support.mamaearth.in/support/home.
#   boAt: https://www.boat-lifestyle.com/ links its support portal https://support.boat-lifestyle.com/ and its
#     Instagram (boat.nirvana) and LinkedIn pages. No published partnership or marketing contact was found; an
#     address that only appears in a script configuration variable was NOT used.
#   Zivame: zivame.com answered 403 (bot protection), so nothing could be verified and no contact is stored.
# Neither brand publishes an influencer/partnership contact on these pages, so only support and social channels
# exist: the UI labels their limitations. Re-verify before relying on them (they become stale after 90 days).
SEED_CONTACTS_VERIFIED_AT: Final[str] = "2026-12-18T10:00:00+00:00"
SEED_BRAND_CONTACTS: Final[dict[str, list[dict]]] = {
    "Mamaearth": [
        {"contact_type": "email", "contact_value": "support@mamaearth.in", "department": "customer_support",
         "description": "Customer-service contact declared on the official website.",
         "source_url": "https://mamaearth.in/", "source_kind": "official_website"},
        {"contact_type": "other_url", "contact_value": "https://support.mamaearth.in/support/home",
         "department": "customer_support", "description": "Official customer support portal (the website's "
         "Contact link).", "source_url": "https://mamaearth.in/", "source_kind": "official_website"},
        {"contact_type": "instagram", "contact_value": "https://www.instagram.com/mamaearth.in/",
         "department": "unknown", "description": "Official Instagram profile linked from the website.",
         "source_url": "https://mamaearth.in/", "source_kind": "official_website"},
        {"contact_type": "linkedin", "contact_value": "https://www.linkedin.com/company/mama-earth-in/",
         "department": "unknown", "description": "Official LinkedIn company page linked from the website.",
         "source_url": "https://mamaearth.in/", "source_kind": "official_website"},
    ],
    "boAt": [
        {"contact_type": "other_url", "contact_value": "https://support.boat-lifestyle.com/",
         "department": "customer_support", "description": "Official customer support portal linked from the "
         "website.", "source_url": "https://www.boat-lifestyle.com/", "source_kind": "official_website"},
        {"contact_type": "instagram", "contact_value": "https://www.instagram.com/boat.nirvana/",
         "department": "unknown", "description": "Instagram profile linked from the official website.",
         "source_url": "https://www.boat-lifestyle.com/", "source_kind": "official_website"},
        {"contact_type": "linkedin", "contact_value": "https://www.linkedin.com/company/boat-lifestyle/",
         "department": "unknown", "description": "LinkedIn company page linked from the official website.",
         "source_url": "https://www.boat-lifestyle.com/", "source_kind": "official_website"},
    ],
}
