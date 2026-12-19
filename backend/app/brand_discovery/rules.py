"""Deterministic brand-candidate rules (Phase 15A). Pure functions: no database, no network, no model.

A candidate is judged from its name and from the article text AROUND each of its validated mentions (the stored,
normalized title/summary; offsets come from article_entities and are re-checked: `field[start:end] == name`).

Outcome per candidate:
  * `rejected`  - a hard noise rule fired (generic term, financial index/currency, public institution, place, publisher,
                  event/league, job title, likely person, extraction noise). Reconsidered when new evidence arrives
                  or the policy version changes; never deleted.
  * `uncertain` - not enough commercial evidence yet (kept, reconsidered on new mentions / policy change).
  * `ambiguous` - looks like a brand, but its identity is unclear (e.g. a group name prefixing several organizations).
  * `accept`    - enough commercial evidence: handed to identity resolution and registration.

`score` is a sum of rule points (documented below), NOT a probability. Context signals:
  * marketing (+3): subject of a marketing verb (launches, partners, signs, ropes in, appoints, unveils...), object of a
    partnership verb ("partners with X"), target of a marketing noun ("brand ambassador for X", "mandate for X"), or the
    employer in a marketing/leadership role ("joins X as Head of Marketing", "CMO at X", "X's CMO").
  * business (+2): subject of a business verb (invests, expands, cuts prices, targets, acquires...).
  * weak (+1): commercial vocabulary anywhere in the same field (brand, campaign, consumers, retail...).
Plus +1 each: title mention, >= 2 articles, >= 2 sources, brand-like spelling (CamelCase, digits, '-', '.ai'),
organization suffix (Ltd, Motors, Bank...), and +1 for strong context in a second article.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass, field

import pycountry

from app.normalization import normalize_name
from app.processing.entities import COMMERCIAL_POSSESSIVE

RULESET_VERSION = "rules-2"  # 15E: possessive commercial cue

# ------------------------------------------------------------------------------------------------ vocabularies
GENERIC_TERMS = {
    "ai", "artificial intelligence", "genai", "gen ai", "digital", "brand", "brands", "branding", "marketing", "media",
    "healthcare", "health", "explained", "time", "state", "states", "centre", "center", "government", "govt",
    "company", "companies", "group", "industry", "business", "economy", "market", "markets", "consumer", "consumers",
    "internet", "web", "online", "data", "tech", "technology", "startup", "startups", "board", "team", "team india",
    "agency", "report", "survey", "study", "india", "indian", "national", "global", "international", "world",
    "covid", "covid 19", "gst", "tax", "budget", "ev", "evs", "esg", "ott", "avod", "svod", "ctv", "dooh", "ooh",
    "d2c", "b2b", "b2c", "fmcg", "msme", "msmes", "sme", "smes", "psu", "psus", "it", "ites", "bfsi", "epc", "ems",
    "fta", "free trade agreement", "bilateral investment treaty", "trade deal", "gen z", "millennials", "apac", "emea",
    "mena", "sea", "ceo", "cmo", "cto", "cfo", "coo", "md", "vp", "svp", "evp", "hr", "pr", "ad", "ads", "seo",
    "ugc", "kpi", "roi", "api", "saas", "llm", "llms", "chatbot", "metaverse", "web3", "crypto", "nft", "nfts",
    "el nino", "el niño", "la nina", "monsoon", "rabi", "kharif", "diwali", "holi", "christmas", "eid", "new year",
}
FINANCIAL_TERMS = {
    "sensex", "bse sensex", "nifty", "nifty 50", "nifty50", "bank nifty", "nifty bank", "nifty it", "nifty psu bank",
    "psu bank", "psu banks", "midcap", "smallcap", "nasdaq", "dow", "dow jones", "s and p 500", "ftse", "nikkei",
    "hang seng", "rupee", "rupees", "inr", "dollar", "us dollar", "euro", "yen", "yuan", "pound", "dirham", "fii",
    "fiis", "fpi", "fpis", "dii", "diis", "fdi", "ipo", "ipos", "sip", "sips", "drhp", "ofs", "nav", "gdp", "cpi",
    "wpi", "repo", "repo rate", "crr", "slr", "bse", "nse", "mcx", "sebi", "rbi", "irdai", "pfrda", "amfi",
}
FINANCIAL_TOKENS = {"sensex", "nifty", "rupee", "midcap", "smallcap"}
INSTITUTIONS = {
    "eu", "european union", "the european union", "european commission", "un", "united nations", "who", "wto",
    "imf", "world bank", "nato", "opec", "g20", "g7", "brics", "asean", "saarc", "nhai", "niti aayog", "isro",
    "nasa", "drdo", "cbi", "ed", "enforcement directorate", "income tax department", "cci", "trai", "dgca",
    "fssai", "cdsco", "bis", "nasscom", "cii", "ficci", "assocham", "iamai", "asci", "iit", "iits", "iim", "iims",
    "aiims", "ugc", "aicte", "cbse", "health canada", "fda", "us fda", "usfda", "ftc", "sec", "fed",
    "federal reserve", "white house", "congress", "bjp", "parliament", "lok sabha", "rajya sabha", "supreme court",
    "high court", "centre", "union cabinet", "cabinet",
}
INSTITUTION_TOKENS = {
    "ministry", "court", "tribunal", "commission", "department", "parliament", "assembly", "government",
    "directorate", "municipal", "corporation of", "police", "army", "navy", "university", "institute", "council",
    "authority", "regulator", "agency of", "embassy", "consulate", "senate", "judiciary", "panchayat", "college",
}
EVENT_TOKENS = {
    "league", "cup", "championship", "championships", "tournament", "olympics", "olympic", "season", "festival",
    "awards", "award", "summit", "conference", "expo", "week", "fest", "trophy", "series", "games", "open",
    "conclave", "arena", "edition", "ipl", "isl", "wpl", "pkl",
}
EVENT_NAMES = {"ipl", "isl", "wpl", "pkl", "indian premier league", "the indian premier league", "indian super league",
               "world cup", "olympics", "asian games", "commonwealth games", "cannes lions"}
ROLE_TOKENS = {
    "ceo", "cmo", "cto", "cfo", "coo", "cbo", "cpo", "cro", "chro", "md", "vp", "svp", "evp", "avp", "gm", "head",
    "chief", "officer", "president", "director", "lead", "manager", "partner", "founder", "cofounder", "co",
    "chairman", "chairperson", "chair", "executive", "senior", "regional", "national", "general", "associate",
    "assistant", "deputy", "vice", "principal", "consultant", "advisor", "adviser", "strategist", "specialist",
}
FUNCTION_TOKENS = {
    "marketing", "brand", "brands", "branding", "communications", "communication", "digital", "growth", "strategy",
    "creative", "content", "media", "sales", "business", "operations", "product", "products", "innovation",
    "innovations", "adoption", "commercialization", "commercialisation", "partnerships", "partnership", "social",
    "pr", "public", "relations", "ai", "data", "analytics", "insights", "consumer", "customer", "experience",
    "technology", "tech", "finance", "people", "talent", "design", "revenue", "monetisation", "monetization",
}
CONNECTOR_TOKENS = {"of", "and", "for", "the", "in", "at", "to", "a", "an", "on", "with"}
SECTION_NAMES = {"explained", "opinion", "editorial", "analysis", "interview", "podcast", "live", "watch",
                 "newsletter", "photos", "video", "videos", "report", "letters", "data point", "the hindu",
                 "businessline", "the hindu businessline", "social samosa", "financial express", "the financial express"}
ORG_SUFFIX_TOKENS = {
    "ltd", "limited", "inc", "pvt", "corp", "corporation", "company", "plc", "llc", "llp", "industries", "motors",
    "motor", "tyres", "electronics", "finance", "capital", "bank", "technologies", "labs", "foods", "pharma",
    "pharmaceuticals", "beverages", "retail", "brands", "ventures", "networks", "studios", "entertainment",
    "airlines", "airways", "hotels", "resorts", "insurance", "securities", "enterprises", "solutions", "systems",
    "creative", "consulting", "communications", "media", "digital", "agency", "fashion", "cosmetics", "group",
    "holdings", "infra", "energy", "power", "steel", "cement", "paints", "auto", "automotive", "logistics",
}
# Forms that do not change WHICH organization a name refers to (identity equivalence for aliases).
LEGAL_SUFFIXES = ("private limited", "pvt ltd", "limited", "ltd", "inc", "incorporated", "corporation", "corp",
                  "company", "co", "plc", "llc", "llp", "pvt", "india")
CITIES = {
    "mumbai", "delhi", "new delhi", "bengaluru", "bangalore", "chennai", "kolkata", "hyderabad", "pune", "ahmedabad",
    "jaipur", "lucknow", "kochi", "surat", "indore", "bhopal", "nagpur", "patna", "chandigarh", "gurugram",
    "gurgaon", "noida", "thane", "vadodara", "coimbatore", "madurai", "visakhapatnam", "vijayawada", "kurnool",
    "mysuru", "mysore", "mangaluru", "thiruvananthapuram", "goa", "ranchi", "bhubaneswar", "guwahati", "dehradun",
    "london", "new york", "paris", "tokyo", "singapore", "dubai", "beijing", "shanghai", "hong kong", "washington",
    "san francisco", "silicon valley", "los angeles", "berlin", "sydney", "toronto", "davos", "geneva", "brussels",
    "southwest asia", "south asia", "southeast asia", "asia", "europe", "africa", "middle east", "north america",
    "latin america", "gulf", "west asia", "venezuela",
}

_VERB_MARKETING = (
    r"launch(?:es|ed|ing)?|introduc(?:es|ed|ing|e)|unveil(?:s|ed|ing)?|roll(?:s|ed)? out|debut(?:s|ed)?|"
    r"partner(?:s|ed)?|team(?:s|ed)? up|tie(?:s|d)? up|collaborat(?:es|ed|ing|e)|join(?:s|ed)? hands|"
    r"sign(?:s|ed)?|rope(?:s|d)? in|onboard(?:s|ed)?|appoint(?:s|ed)?|names|named|elevate(?:s|d)?|hire(?:s|d)?|"
    r"welcome(?:s|d)?|bag(?:s|ged)?|secure(?:s|d)?|win(?:s)?|won|announce(?:s|d)?|rebrand(?:s|ed)?|"
    r"sponsor(?:s|ed)?|add(?:s|ed)?|bring(?:s)?|brought|turn(?:s|ed)?|release(?:s|d)?|present(?:s|ed)?|"
    r"celebrate(?:s|d)?|unveiling|ink(?:s|ed)?|strengthen(?:s|ed)?|reveal(?:s|ed)?|"
    r"open(?:s|ed)?|enter(?:s|ed)?|outline(?:s|d)?|showcase(?:s|d)?|drop(?:s|ped)? (?:a|its|new)"
)
_VERB_BUSINESS = (
    r"invest(?:s|ed)?|expand(?:s|ed)?|acquire(?:s|d)?|raise(?:s|d)?|cut(?:s)?|hike(?:s|d)?|slash(?:es|ed)?|"
    r"target(?:s|ed)?|expect(?:s|ed)?|plan(?:s|ned)?|eye(?:s|d)?|post(?:s|ed)?|report(?:s|ed)?|record(?:s|ed)?|"
    r"sell(?:s)?|sold|buy(?:s)?|bought|double(?:s|d)?|grow(?:s)?|grew|set(?:s)? up|build(?:s)?|"
    r"export(?:s|ed)?|manufactur(?:es|ed|e)|seek(?:s)?|sought|list(?:s|ed)?|merge(?:s|d)?"
)
_PERSON_AFTER = re.compile(
    r"^(?:\s*,)?\s+(?:joins|joined|takes charge|took charge|takes over|steps down|stepped down|dies|died|passes away|"
    r"passed away|resigns|resigned|quits|moves on|is appointed|has been appointed|elevated|named|retires|"
    r"the man|the woman)\b|^\s*,\s+(?:the man|the woman|who|aged|\d{2}\b)", re.IGNORECASE)
_PERSON_BEFORE = re.compile(r"\b(?:appoints|appointed|names|elevates|promotes|hires|welcomes|declares|actor|actress|"
                            r"cricketer|star|singer|influencer|creator|Mr|Ms|Mrs|Dr|Shri|Smt)\.?\s+$", re.IGNORECASE)
_SUBJECT_TAIL = re.compile(
    r"^(?:\s+(?:India|Group|Global))?(?:\s*(?:'s|’s))?"
    r"(?:\s+(?:and|&|,)\s+(?:[A-Z][\w.&’'-]*\s+){1,4}?)?"
    r"\s+(?:to\s+|will\s+|has\s+|have\s+|is\s+|now\s+|also\s+|officially\s+|today\s+)?"
    rf"(?:(?P<m>{_VERB_MARKETING})|(?P<b>{_VERB_BUSINESS}))\b", re.IGNORECASE)
_CLAUSE_START = re.compile(r"(?:^|[:;|]\s*|\.\s+|,\s+)(?:(?:the|homegrown|indian|travel|d2c|beauty|fashion|food|"
                           r"tech|fintech|edtech|brand|agency|startup|platform|company|firm|retailer|label|"
                           r"[a-z]+(?:-[a-z]+)?)\s+){0,2}$", re.IGNORECASE)
_COORDINATED = re.compile(r"(?:[A-Z][\w.&’'-]*\s+){1,4}(?:and|&)\s+$")
_ROLE_WORDS = (r"CMO|CEO|COO|CTO|CFO|CBO|chief|head|lead|director|officer|VP|vice[- ]president|president|founder|"
               r"co-founder|marketing|brand|managing director|MD|partner|GM|general manager")
_EMPLOYER_BEFORE = re.compile(rf"\b(?:{_ROLE_WORDS})\b[^.;|]{{0,40}}\b(?:at|of)\s+$|\b(?:joins|joined|join)\s+$",
                              re.IGNORECASE)
_EMPLOYER_AFTER = re.compile(rf"^(?:\s+India)?(?:'s|’s)\s+(?:\w+\s+){{0,2}}(?:{_ROLE_WORDS})\b|^\s+as\s+(?:its\s+|the\s+|new\s+)?"
                             rf"(?:\w+\s+){{0,3}}(?:{_ROLE_WORDS})\b", re.IGNORECASE)
_MARKETING_OBJECT_BEFORE = re.compile(
    r"\b(?:ambassadors?|campaign|mandate|account|partner|partnership|collaboration|tie-up|association|"
    r"sponsorship|sponsor|face|faces|launch|debut|association)\s+(?:for|with|of|by|from)\s+(?:the\s+)?$|"
    r"\b(?:partners?|partnered|teams? up|teamed up|ties? up|tied up|collaborates?|collaborated|joins hands|"
    r"joined hands|associates?)\s+with\s+(?:the\s+)?$|"
    r"\b(?:signs|signed|onboards|onboarded|ropes in|roped in|acquires|acquired|backs|backed)\s+$|"
    r"\b(?:brand|label|maker|retailer|platform|app|chain|company|firm|startup|D2C brand)\s+$", re.IGNORECASE)
_WEAK_COMMERCIAL = re.compile(
    r"\b(?:brands?|branding|marketing|campaigns?|consumers?|customers?|launch(?:es|ed)?|products?|sales|retail|"
    r"stores?|outlets?|d2c|direct-to-consumer|e-?commerce|advertis\w*|ads?|sponsor\w*|ambassadors?|collaborations?|"
    r"partnerships?|influencers?|creators?|shopping|collection|range|menu|app|subscribers|festive|mandate|agency|"
    r"activewear|apparel|beauty|skincare|haircare|snacks?|beverages?|fashion|gadgets?|smartphones?|streaming|"
    r"tagline|logo|jersey|commercials?|tvc|ad film)\b", re.IGNORECASE)
_VERB_INSIDE_NAME = re.compile(rf"\s(?:{_VERB_MARKETING}|{_VERB_BUSINESS}|says|said)\s")  # lowercase verbs only
_WORD = re.compile(r"[\w’'&.+-]+", re.UNICODE)


def _places() -> set[str]:
    names = set(CITIES)
    for c in pycountry.countries:
        for attr in ("name", "common_name", "official_name"):
            v = getattr(c, attr, None)
            if v:
                names.add(normalize_name(v))
    for s in pycountry.subdivisions.get(country_code="IN") or []:
        names.add(normalize_name(s.name))
    names |= {"us", "u s", "usa", "uk", "u k", "uae", "the us", "the uk", "america", "britain", "the netherlands"}
    return names


PLACES = _places()


def strip_the(norm: str) -> str:
    return norm[4:] if norm.startswith("the ") else norm


def identity_base(norm: str) -> str:
    """Normalized name without leading 'the' and trailing legal/regional forms ("TVS Motor Company" -> "tvs motor")."""
    base = strip_the(norm)
    changed = True
    while changed:
        changed = False
        for suffix in LEGAL_SUFFIXES:
            if base.endswith(" " + suffix) and len(base) > len(suffix) + 1:
                base = base[: -len(suffix) - 1].rstrip()
                changed = True
    return base


def compact(text: str) -> str:
    return "".join(ch for ch in normalize_name(text) if ch.isalnum())


# ------------------------------------------------------------------------------------------------ evidence model
@dataclass(frozen=True)
class MentionEvidence:
    entity_id: str
    article_id: str
    source_id: str | None
    name: str
    source_field: str
    start: int | None
    end: int | None
    text: str  # the stored field (title or summary)

    @property
    def valid(self) -> bool:
        return (self.start is not None and self.end is not None and 0 <= self.start < self.end <= len(self.text)
                and self.text[self.start:self.end] == self.name)

    @property
    def left(self) -> str:
        return self.text[max(0, (self.start or 0) - 80):self.start or 0]

    @property
    def right(self) -> str:
        return self.text[self.end or 0:(self.end or 0) + 100]

    def quote(self, width: int = 160) -> str:
        """A short verbatim span of the article around the mention (stored text, never generated)."""
        s, e = self.start or 0, self.end or 0
        lo = max(0, s - (width - (e - s)) // 2)
        return self.text[lo:lo + width]


@dataclass
class MentionSignals:
    marketing: bool = False
    business: bool = False
    weak: bool = False
    person: bool = False
    fragment: bool = False
    kinds: list[str] = field(default_factory=list)


@dataclass
class Assessment:
    outcome: str  # accept | uncertain | rejected | ambiguous
    score: int
    reasons: list[str]
    identity_verification: str
    features: dict
    evidence: list[dict]


def mention_signals(m: MentionEvidence) -> MentionSignals:
    sig = MentionSignals()
    left, right = m.left, m.right
    subject = _CLAUSE_START.search(left) is not None or _COORDINATED.search(left) is not None
    tail = _SUBJECT_TAIL.match(right)
    if subject and tail:
        if tail.group("m"):
            sig.marketing = True
            sig.kinds.append("subject_marketing_verb")
        else:
            sig.business = True
            sig.kinds.append("subject_business_verb")
    if _EMPLOYER_BEFORE.search(left) and re.match(r"^\s+as\b", right, re.IGNORECASE):
        sig.marketing = True
        sig.kinds.append("employer_of_role")
    elif _EMPLOYER_BEFORE.search(left) and not re.search(r"\b(?:joins|joined|join)\s+$", left, re.IGNORECASE):
        sig.marketing = True
        sig.kinds.append("employer_of_role")
    if _EMPLOYER_AFTER.match(right) and not _PERSON_BEFORE.search(left):
        possessive = re.match(r"^(?:\s+India)?(?:'s|’s)", right) is not None
        if possessive:
            sig.marketing = True
            sig.kinds.append("possessive_role")
    if _MARKETING_OBJECT_BEFORE.search(left):
        sig.marketing = True
        sig.kinds.append("marketing_object")
    if COMMERCIAL_POSSESSIVE.match(right) and not _PERSON_BEFORE.search(left):  # "X’s latest sale campaign"
        sig.marketing = True
        sig.kinds.append("possessive_commercial")
    if _WEAK_COMMERCIAL.search(m.text):
        sig.weak = True
    if _PERSON_AFTER.match(right) or (_PERSON_BEFORE.search(left) and re.match(r"^\s+as\b", right, re.IGNORECASE)):
        sig.person = True
    words = left.rstrip().split()
    if left.endswith(" ") and words and re.fullmatch(r"[A-Z][a-z]{2,}", words[-1]) and len(m.name.split()) == 1:
        prev = words[-1].lower()
        if prev not in CONNECTOR_TOKENS and not re.fullmatch(rf"(?:{_VERB_MARKETING}|{_VERB_BUSINESS})", prev):
            sig.fragment = True  # "Sanya Malhotra" -> the mention "Malhotra" is part of a longer (person) name
    return sig


def surname_evidence(display: str, mentions: list[MentionEvidence]) -> bool:
    """A one-word name that elsewhere in its articles directly follows a capitalized given name ("appointed Ekta Checker
    ... Checker brings") is most likely a person's surname, even where it later stands alone as a sentence subject."""
    if " " in display.strip() or not display[:1].isupper():
        return False
    pattern = re.compile(rf"\b([A-Z][a-z]{{2,}})\s+{re.escape(display)}\b")
    for m in mentions:
        for match in pattern.finditer(m.text):
            prev = match.group(1).lower()
            start = match.start(1)
            sentence_start = start == 0 or m.text[:start].rstrip().endswith((".", ":", "|", "?", "!"))
            if prev not in CONNECTOR_TOKENS and not sentence_start \
                    and not re.fullmatch(rf"(?:{_VERB_MARKETING}|{_VERB_BUSINESS})", prev):
                return True
    return False


def hard_rule(display: str, norm: str, publishers: set[str]) -> str | None:
    """Noise categories that are never commercial brands by themselves."""
    base = strip_the(norm)
    tokens = base.split()
    if len(compact(base)) < 2:
        return "too_short"
    if len(tokens) > 6:
        return "too_long_extraction_noise"
    if _VERB_INSIDE_NAME.search(f" {display} "):
        return "extraction_noise_contains_verb"
    if re.search(r"\s(?:at|for|as|from|on|with)\s", f" {display} "):
        return "extraction_noise_phrase"  # "Brand Marketing at Shaadi.com", "JioStar for Season 6"
    if re.search(r"\b(?:19|20)\d{2}\b", display) or re.fullmatch(r"[\d.,\s]+", display):
        return "dated_title_number_or_event"  # "The FICCI-EY 2026" (a report), "84,459.91"
    if base in GENERIC_TERMS or norm in GENERIC_TERMS:
        return "generic_term"
    if base in FINANCIAL_TERMS or any(t in FINANCIAL_TOKENS for t in tokens):
        return "financial_index_or_market_term"
    if base in INSTITUTIONS or norm in INSTITUTIONS or any(t in INSTITUTION_TOKENS for t in tokens) \
            or (len(tokens) >= 2 and " ".join(tokens[-2:]) in {"high court", "supreme court"}):
        return "public_institution"
    if base in PLACES or norm in PLACES:
        return "place_name"
    if base in publishers or norm in publishers or base in SECTION_NAMES:
        return "publisher_or_section"
    if base in EVENT_NAMES or (tokens and tokens[-1] in EVENT_TOKENS) or any(t in {"league", "olympics", "championship"}
                                                                              for t in tokens):
        return "event_or_property"
    if len(tokens) > 1 and tokens[-1] in {"marketing", "sales", "partnerships", "operations", "strategy", "growth",
                                          "communications", "branding"} and not name_features(display, norm)["org_suffix"]:
        return "job_title_or_generic_phrase"  # "Premium EV Marketing" (a department in "Head of Premium EV Marketing")
    meaningful = [t for t in tokens if t not in CONNECTOR_TOKENS]
    if meaningful and all(t in ROLE_TOKENS or t in FUNCTION_TOKENS for t in meaningful):
        return "job_title_or_generic_phrase"
    if any(t in {"ceo", "cmo", "cto", "cfo", "coo", "md", "vp"} for t in tokens) and len(tokens) > 1:
        return "contains_job_title"
    if all(t in GENERIC_TERMS or t in FUNCTION_TOKENS or t in CONNECTOR_TOKENS for t in tokens):
        return "generic_term"
    return None


def name_features(display: str, norm: str) -> dict[str, bool]:
    tokens = strip_the(norm).split()
    letters = [ch for ch in display if ch.isalpha()]
    camel = any(a.islower() and b.isupper() for a, b in zip(display, display[1:], strict=False))
    return {
        "brandlike_spelling": camel or bool(re.search(r"[A-Za-z]\d|\d[A-Za-z]", display))
        or bool(re.search(r"[A-Za-z]-[A-Za-z]", display)) or bool(re.search(r"\.(?:ai|com|in|io|co)\b", display, re.I)),
        "org_suffix": any(t in ORG_SUFFIX_TOKENS for t in tokens[1:]),
        "short_acronym": bool(letters) and all(ch.isupper() for ch in letters) and len(compact(display)) <= 3,
        "all_lowercase": bool(letters) and all(ch.islower() for ch in letters),
        "possessive": bool(re.search(r"(?:'s|’s)$", display)),
    }


@dataclass(frozen=True)
class Policy:
    """Acceptance thresholds. Changing any value changes `version`, which re-queues every unresolved candidate."""

    min_register_score: int = 4
    min_score_short_or_lowercase: int = 5
    group_prefix_min_orgs: int = 2

    @property
    def version(self) -> str:
        import hashlib
        import json

        params = json.dumps({"rules": RULESET_VERSION, "min": self.min_register_score,
                             "min_short": self.min_score_short_or_lowercase, "group": self.group_prefix_min_orgs},
                            sort_keys=True)
        return f"bd1-{hashlib.sha256(params.encode()).hexdigest()[:10]}"

    def as_dict(self) -> dict:
        return {"ruleset": RULESET_VERSION, "min_register_score": self.min_register_score,
                "min_score_short_or_lowercase": self.min_score_short_or_lowercase,
                "group_prefix_min_orgs": self.group_prefix_min_orgs, "version": self.version}


def assess(display: str, norm: str, mentions: Iterable[MentionEvidence], *, publishers: set[str],
           longer_org_names: int = 0, policy: Policy = Policy()) -> Assessment:
    """Judge one candidate. `longer_org_names` = distinct non-rejected candidate/brand names that START with this
    name plus more words (e.g. 'tata' -> 'tata motors', 'tata electronics'): a group/parent-name ambiguity signal."""
    mentions = list(mentions)
    valid = [m for m in mentions if m.valid]
    invalid = len(mentions) - len(valid)
    reasons: list[str] = []
    if invalid:
        reasons.append("invalid_evidence_ignored")
    feats = name_features(display, norm)
    per_article: dict[str, MentionSignals] = {}
    evidence: list[dict] = []
    for m in valid:
        sig = mention_signals(m)
        agg = per_article.setdefault(m.article_id, MentionSignals())
        agg.marketing |= sig.marketing
        agg.business |= sig.business
        agg.weak |= sig.weak
        agg.person |= sig.person
        agg.fragment |= sig.fragment
        agg.kinds.extend(k for k in sig.kinds if k not in agg.kinds)
        if len(evidence) < 5 and (sig.marketing or sig.business or len(evidence) < 2):
            evidence.append({"entity_id": m.entity_id, "article_id": m.article_id, "field": m.source_field,
                             "quote": m.quote(), "signals": sig.kinds})
    evidence.sort(key=lambda e: (not e["signals"], e["field"] != "title"))  # strongest, title-first quotes first
    articles = len(per_article)
    sources = len({m.source_id for m in valid if m.source_id})
    marketing_articles = sum(1 for s in per_article.values() if s.marketing)
    business_articles = sum(1 for s in per_article.values() if s.business and not s.marketing)
    weak_articles = sum(1 for s in per_article.values() if s.weak)
    person_articles = sum(1 for s in per_article.values() if s.person)
    fragment_articles = sum(1 for s in per_article.values() if s.fragment)
    title_mention = any(m.source_field == "title" for m in valid)
    score = 0
    if marketing_articles:
        score += 3
    elif business_articles:
        score += 2
    if marketing_articles + business_articles >= 2:
        score += 1
    score += int(weak_articles > 0) + int(title_mention) + int(articles >= 2) + int(sources >= 2)
    score += int(feats["brandlike_spelling"]) + int(feats["org_suffix"])
    features = {"articles": articles, "sources": sources, "valid_mentions": len(valid), "invalid_mentions": invalid,
                "marketing_articles": marketing_articles, "business_articles": business_articles,
                "weak_articles": weak_articles, "person_articles": person_articles,
                "fragment_articles": fragment_articles, "title_mention": title_mention,
                "longer_org_names": longer_org_names, **feats}
    identity = "unverified"
    if marketing_articles + business_articles >= 1:
        strong_sources = {m.source_id for m in valid if m.source_id and
                          (per_article[m.article_id].marketing or per_article[m.article_id].business)}
        identity = "multi_source" if len(strong_sources) >= 2 else "article_evidence"

    def result(outcome: str, *why: str) -> Assessment:
        return Assessment(outcome, score, reasons + list(why), identity if outcome == "accept" else
                          ("unverified" if outcome == "rejected" else identity), features, evidence)

    if not valid:
        return result("uncertain", "no_valid_evidence")
    noise = hard_rule(display, norm, publishers)
    if noise:
        return result("rejected", noise)
    if person_articles and person_articles >= articles - person_articles and not feats["org_suffix"]:
        return result("rejected", "likely_person")
    if (fragment_articles == articles or surname_evidence(display, valid)) and not feats["org_suffix"] \
            and not feats["brandlike_spelling"]:
        return result("uncertain", "possible_name_fragment")
    if feats["possessive"]:
        return result("uncertain", "possessive_fragment")
    if not (marketing_articles or business_articles):
        return result("uncertain", "no_commercial_context" if not weak_articles else "weak_commercial_context_only")
    needed = policy.min_register_score
    if feats["short_acronym"] or feats["all_lowercase"]:
        needed = max(needed, policy.min_score_short_or_lowercase)
    if score < needed:
        return result("uncertain", "score_below_threshold")
    if longer_org_names >= policy.group_prefix_min_orgs:
        return result("ambiguous", "group_or_parent_name_prefix")
    return result("accept", "commercial_context", *(["multi_source_evidence"] if identity == "multi_source" else []))
