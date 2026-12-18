"""Deterministic sponsorship-signal classification of one (article, linked brand) pair.

Input is untrusted stored text (title + summary). Output says WHAT commercial activity the article reports
(app.agents.signals.SIGNAL_TYPES), WHICH ROLE the brand plays in it (responsible brand vs agency, publisher, venue,
partner, parent or incidental mention), HOW STRONG the textual evidence is, and the verbatim sentence that supports
it. Nothing here is a probability; strengths are ordinal labels from fixed patterns.

Rules, in short:
  * text is split into sentences (the title is one sentence); only sentences that mention the brand count;
  * a signal pattern (e.g. "launches ... campaign", "signs X as brand ambassador") must occur in that sentence;
  * the brand must be RESPONSIBLE for it: the sentence subject ("Nykaa ropes in ..."), the beneficiary
    ("... brand ambassador for Curlsense"), the named sponsor ("... has named Be10X as its official AI partner"),
    or a co-subject ("Nike and SKIMS bring ..."). Agencies winning mandates, publishers, venues, partners named
    after "with", parent companies acting for a sub-brand and other mentions never own the signal;
  * appointments, executive moves, interviews/commentary and corporate news are not marketing signals;
  * strong = an explicit pattern in the title (or the lead summary sentence) with the brand responsible and named
    in the title; context signals (funding, expansion, rebrands, agency mandates) are never stronger than moderate;
  * dates are extracted only when stated explicitly next to the signal ("on December 17", "from January 4 to 19").
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime, timedelta

from app.normalization import normalize_name

RULESET = "signals-rules-4"  # 2: B2B cue; 3: full-text sentences, audience + relevance; 4: audience from the activity
STRENGTH_RANK = {"none": 0, "weak": 1, "moderate": 2, "strong": 3}
# Higher = more relevant to creator sponsorship (mirrors the matching intent weights; used only for tie-breaks).
SIGNAL_PRIORITY = {"public_creator_recruitment": 9, "explicit_collaboration_invitation": 8,
                   "influencer_campaign": 7, "marketing_campaign": 6, "product_launch": 5, "seasonal_promotion": 4,
                   "brand_partnership": 3, "market_expansion": 2, "funding_announcement": 1}
CONTEXT_SIGNALS = frozenset({"funding_announcement", "market_expansion"})
MODERATE_ONLY_SUBTYPES = frozenset({"agency_mandate", "rebrand", "capacity_investment", "investment", "acquisition"})

_W = r"[\w’'&.,+-]+"           # one word (brand names contain . & + - ’)


def _gap(n: int) -> str:
    """Up to n words."""
    return rf"(?:{_W}\s+){{0,{n}}}"


def _tight_gap(n: int) -> str:
    """Up to n words, never crossing a preposition (keeps "launches ... range" inside one phrase)."""
    return rf"(?:(?!(?:for|to|with|amid|after|on|at|in)\b){_W}\s+){{0,{n}}}"


# ------------------------------------------------------------------------------------------ patterns
@dataclass(frozen=True)
class Pattern:
    signal_type: str
    subtype: str
    regex: re.Pattern
    strength: str = "strong"
    open_call: bool = False


def _p(signal, subtype, rx, strength="strong", open_call=False) -> Pattern:
    return Pattern(signal, subtype, re.compile(rx, re.IGNORECASE), strength, open_call)


_CREATORS = r"(?:content\s+)?(?:creators?|influencers?|youtubers|instagrammers|ugc\s+creators?|micro-influencers?)"
_FESTIVE = (r"(?:diwali|deepavali|holi|christmas|new\s+year|valentine'?s?|eid|ramadan|navratri|durga\s+puja|onam|pongal|"
            r"raksha\s+bandhan|rakhi|independence\s+day|republic\s+day|black\s+friday|cyber\s+monday|festive|"
            r"end[- ]of[- ]season|big\s+billion\s+days|great\s+indian\s+festival|summer|monsoon|winter|year-end)")

PATTERNS: tuple[Pattern, ...] = (
    # creator-facing calls (explicit open calls are observed facts, not reviewer confirmation)
    _p("public_creator_recruitment", "open_call",
       rf"\b(?:invit\w*|call(?:s|ing)?\s+(?:for|on)|looking\s+for|seek(?:s|ing)?|recruit\w*)\s+{_gap(3)}{_CREATORS}"
       rf"[^.]{{0,60}}\b(?:to\s+)?(?:apply|register|sign\s+up|submit|participate|join|send|enrol\w*)\b",
       open_call=True),
    _p("public_creator_recruitment", "open_call",
       rf"\b{_CREATORS}\s+(?:can|may|are\s+invited\s+to|are\s+encouraged\s+to)\s+(?:apply|register|sign\s+up|submit|"
       rf"participate|enrol\w*)\b", open_call=True),
    _p("public_creator_recruitment", "creator_programme",
       rf"\b(?:launch\w*|unveil\w*|introduc\w*|open\w*|announc\w*)\s+{_gap(4)}(?:creator|influencer|affiliate|"
       rf"ambassador)\s+(?:programme|program|fund|network|accelerator|community)\b"),
    _p("influencer_campaign", "influencer_campaign",
       rf"\b(?:influencer|creator)(?:[- ](?:led|first|driven|marketing|focused))?\s+(?:campaign|activation|"
       rf"collaboration|collab|series|initiative|drive)\b"),
    _p("influencer_campaign", "creator_collaboration",
       rf"\b(?:partner\w*|collaborat\w*|team\w*\s+up|tie\w*\s+up|ties\s+up|work\w*|join\w*\s+hands)\s+with\s+"
       rf"(?:over\s+|more\s+than\s+)?(?:\d+\s+|several\s+|leading\s+|popular\s+|top\s+)?{_gap(2)}{_CREATORS}\b"),
    _p("influencer_campaign", "creator_collaboration",
       rf"\b(?:ropes?|roped|onboard\w*|enlists?|signs?|signed)\s+(?:in\s+)?(?:over\s+)?(?:\d+\s+)?{_gap(2)}{_CREATORS}\b"),
    # marketing activity
    _p("marketing_campaign", "ambassador",
       r"\b(?:brand\s+ambassadors?|ambassadors?|brand\s+faces?|faces?\s+of|new\s+faces?|brand\s+endorsers?)\b"),
    _p("marketing_campaign", "sponsorship",
       rf"\b(?:official|title|associate|presenting|principal|co-powered|powered[- ]by)\s+{_gap(3)}(?:partner|sponsor)\b"
       rf"|\bsponsor(?:s|ship|ed|ing)?\b|\bjersey\b"),
    _p("marketing_campaign", "campaign",
       rf"\b(?:launch\w*|unveil\w*|roll\w*\s+out|debut\w*|kick\w*\s+off|introduc\w*|releas\w*|turns?|unveils|"
       rf"premier\w*|drops?|returns?\s+with)\s+{_gap(6)}(?:campaign|ad\s+film|brand\s+film|digital\s+film|tvc|"
       rf"commercials?|ad\s+spots?|micro-drama\s+series|web\s+series|branded\s+series)\b"),
    _p("marketing_campaign", "campaign",
       rf"\b(?:new|latest|integrated|digital|festive|year-end|brand|marketing|ad|advertising)\s+{_gap(2)}campaign\b"
       rf"|\bcampaign\s+(?:titled|called|named)\b"),
    _p("marketing_campaign", "rebrand",
       rf"\b(?:new|introduc\w*|unveil\w*|launch\w*|refresh\w*|revamp\w*)\s+{_gap(3)}(?:tagline|logo|brand\s+identity|"
       rf"visual\s+identity|identity|brand\s+positioning|packaging)\b|\brebrand\w*\b", "moderate"),
    _p("marketing_campaign", "agency_mandate",
       rf"\b(?:mandate|agency\s+on\s+record|aor|creative\s+partner|communications\s+partner|media\s+agency|"
       rf"creative\s+agency|digital\s+agency|pr\s+agency)\b", "moderate"),
    _p("seasonal_promotion", "sale",
       rf"\b{_FESTIVE}\s+{_gap(2)}(?:sale|offers?|discounts?|deals?|promotions?|campaign|collection|edition|drop)\b"
       rf"|\b(?:sale|offers?|discounts?|deals?)\s+{_gap(3)}(?:for|this|on)\s+{_FESTIVE}\b"),
    # products and commercial developments
    _p("product_launch", "launch",
       rf"\b(?:launch\w*|unveil\w*|introduc\w*|roll\w*\s+out|debut\w*|bring\w*|releas\w*|adds?|added|expands?|"
       rf"upgrad\w*)\s+{_tight_gap(8)}(?:range|collections?|products?|variants?|editions?|apps?|features?|tools?|"
       rf"platform|services?|phones?|smartphones?|cars?|suvs?|models?|drinks?|beverages?|line|lineup|programs?|"
       rf"programmes?|agents?|interface|devices?|flavours?|flavors?|menu|outlets?|stores?|collaboration|brand|"
       rf"capabilities|integration|subscription|plans?|wearables?|laptops?|footwear|apparel|skincare)\b"),
    _p("product_launch", "launch", r"\b(?:the\s+)?launch\s+of\b"),
    # "Hungama introduces BrandLoreIQ": a named product without a generic noun -> moderate only
    _p("product_launch", "named_launch",
       r"\b(?:launch(?:es|ed)?|unveil(?:s|ed)?|introduc(?:es|ed)|debut(?:s|ed)?|rolls?\s+out)\s+(?:its\s+|the\s+|a\s+)?"
       r"(?-i:[A-Z][\w’'+-]{2,})", "moderate"),
    _p("brand_partnership", "partnership",
       rf"\b(?:partner(?:s|ed|ing)?\s+with|partnership\s+with|in\s+partnership|team\w*\s+up|tie\w*\s+up|ties\s+up|"
       rf"join\w*\s+hands|collaborat\w*\s+with|collaboration\s+with|alliance\s+with|strategic\s+alliance|joint\s+"
       rf"{_gap(2)}(?:venture|brand|collection|initiative)|signs?\s+(?:an?\s+)?(?:mou|agreement|deal)|"
       rf"partners\s+(?:\w+\s+){{0,3}}(?:clubs?|teams?|leagues?|brands?|platforms?))\b"),
    _p("brand_partnership", "media_rights",
       r"\b(?:broadcast|streaming|media|telecast)\s+(?:and\s+\w+\s+)?(?:\w+\s+)?(?:rights|partner)\b", "moderate"),
    _p("market_expansion", "expansion",
       rf"\b(?:expand\w*\s+(?:into|to|in|its\s+(?:presence|footprint|retail|offline|operations|salon|store))|"
       rf"enter\w*\s+(?:the\s+)?{_gap(4)}(?:market|segment|category)|forays?\s+into|foray\s+into|"
       rf"opens?\s+(?:its\s+)?(?:first|new|flagship|\d+\w*)\s+{_gap(2)}(?:store|outlet|office|showroom|salon)|"
       rf"(?:launch|arrive|debut)\w*\s+in\s+india|to\s+india)\b", "moderate"),
    _p("market_expansion", "capacity_investment",
       rf"\b(?:invest\w*\s+{_gap(3)}(?:in\s+)?(?:a\s+)?new\s+(?:plant|facility|factory|unit)|capacity\s+expansion|"
       rf"new\s+(?:plant|facility|factory))\b", "moderate"),
    _p("funding_announcement", "funding",
       rf"\b(?:rais\w*\s+{_gap(3)}(?:funding|round|capital|\$|rs\.?|inr|₹|crore|million)|funding\s+round|"
       rf"series\s+[a-f]\b|seed\s+round|pre-series)", "moderate"),
    _p("funding_announcement", "investment", r"\b(?:to\s+)?invest\w*\s+(?:₹|rs\.?|inr|\$|usd)\s?[\d,.]+", "moderate"),
    _p("funding_announcement", "acquisition",
       r"\b(?:acquir\w*|acquisition\s+of|controlling\s+stake|sell\w*\s+(?:a\s+)?(?:controlling\s+|majority\s+)?stake|"
       r"merger\s+with|buys?\s+(?:a\s+)?(?:\d+%\s+)?stake)\b", "moderate"),
)

# Non-signals (reasons only).
_APPOINTMENT = re.compile(
    r"\b(?:appoint\w*|elevat\w*|promot\w*|(?:names?|announc\w*|welcomes?)\s+\w+(?:\s+\w+){0,3}\s+as\s+(?:its\s+)?(?:new\s+)?(?:chief|head|"
    r"cmo|ceo|cfo|cto|coo|vp|vice|president|director|lead|partner|officer|manager|chairman|md|gm)|joins?\s+"
    r"(?:\w+\s+){0,5}as|join(?:ed|s)\s+[\w’'&.-]+|takes?\s+charge|steps?\s+down|exits?|resign\w*|quits?|"
    r"to\s+lead|new\s+(?:role|chapter)|board\s+of\s+directors|independent\s+directors?|re-?appoint\w*|"
    r"moves?\s+on|hires?|hired|onboards?\s+\w+\s+\w+\s+as\s+(?:chief|head|vp))\b", re.IGNORECASE)
_COMMENTARY_TITLE = re.compile(
    r"^(?:how|why|what|when|where|who|is|are|can|should|inside|decoding|the\s+making\s+of|title\s+aside|opinion|"
    r"guest\s+column|interview|in\s+conversation|q\s*&\s*a)\b|\?\s*$|:\s*(?:report|study|survey|cmo\s+\w+(?:\s+\w+)?|"
    r"ceo\s+\w+(?:\s+\w+)?)\s*$|\b(?:cmo|ceo|cbo|founder)\W+s?\s+on\s+\w+ing\b|\bexpects?\b|\bdominated\b|"
    r"\breport\b|\bsurvey\b", re.IGNORECASE)
_CORPORATE = re.compile(
    r"\b(?:quarterly|q[1-4]\s+results|net\s+profit|revenue\s+(?:grew|rose|fell)|share\s+price|shares\s+(?:rose|fell)|"
    r"ipo|listing|price\s+cut|cuts?\s+(?:\w+\s+){0,3}prices|board|layoffs?|lawsuit|penalty|fine[ds]?|probe)\b",
    re.IGNORECASE)
# Phase 15C relevance cues (generic vocabulary, never brand names). Who the activity is for, and whether it is the
# kind of activity brands support with creators, as opposed to operational or industrial business news.
_CREATOR_CUES = re.compile(
    r"\b(?:influencers?|content\s+creators?|creators?|youtubers?|instagrammers?|bloggers?|vloggers?|ugc|"
    r"brand\s+ambassadors?|ambassadors?|celebrit(?:y|ies)|social\s+media\s+(?:campaign|push|challenge)|"
    r"digital\s+campaign|ad\s+film|brand\s+film|reels?|shorts|hashtag|#\w+|meme|collab(?:oration)?s?)\b", re.IGNORECASE)
_CONSUMER_CUES = re.compile(
    r"\b(?:consumers?|customers?|shoppers?|buyers?|users?|fans|viewers|audiences?|famil(?:y|ies)|women|men|kids|"
    r"gen\s*z|millennials|households|travell?ers|gamers|parents|students|riders|"
    r"priced\s+at|available\s+(?:on|at|in|across)|stores?|outlets?|d2c|e-?commerce|online\s+store|app\s+store|"
    r"skincare|haircare|makeup|cosmetics?|apparel|fashion|footwear|snacks?|beverages?|drinks?|chocolates?|"
    r"smartphones?|earbuds|wearables?|gaming|streaming|ott|subscribers?|festive|diwali|holi|sale|discounts?|offers?)\b",
    re.IGNORECASE)
_BUSINESS_CUES = re.compile(
    r"\b(?:for|helps?|helping|enables?|lets?|allows?|platform\s+for|tools?\s+for)\s+(?:\w+\s+){0,2}"
    r"(?:brands|agencies|marketers|advertisers|enterprises?|businesses|companies|retailers|publishers|sellers|"
    r"merchants|manufacturers|developers|banks|insurers|hospitals)\b|"
    r"\b(?:enterprise|b2b|saas|martech|ad\s*tech|api|marketing\s+(?:budgets?|teams?|tools?|technology)|"
    r"agentic\s+marketing|brand\s+briefs?|procurement|data\s+cent(?:re|er)s?)\b", re.IGNORECASE)
_INDUSTRIAL_CUES = re.compile(
    r"\b(?:manufactur\w*|factory|plant(?!-)|production\s+(?:capacity|line|facility)|supply\s+chain|supplier|"
    r"solar\s+(?:panels?|modules?|cells?)|semiconductors?|chips?\s+(?:plant|fab)|battery\s+cells?|"
    r"components?|industrial|r&d|research\s+and\s+development|joint\s+development|develop\s+(?:\w+\s+){0,3}"
    r"(?:panels?|modules?|cells?|components?|materials?)|capex|infrastructure)\b", re.IGNORECASE)
_OPERATIONAL_CUES = re.compile(
    r"\b(?:repairs?|warranty|service\s+(?:cent(?:re|er)s?|programs?|programmes?|network)|customer\s+support|"
    r"recalls?|outage|safety\s+(?:features?|measures?|tools?)|parental\s+controls?|screen\s+time|"
    r"teen(?:age)?(?:s|ers)?(?:'s|’s)?\s+(?:accounts?|safety|protections?)|limit(?:s|ing)?\s+(?:\w+\s+){0,3}"
    r"(?:time|access|usage)|restrictions?|privacy|compliance|regulat\w+|policy\s+(?:update|change)|"
    r"terms\s+of\s+service|settlement|tariffs?|price\s+(?:hike|cut|increase)|layoffs?|"
    r"stake|acquisition|acquires?|merger|ipo)\b", re.IGNORECASE)
DIRECT_SUBTYPES = frozenset({"ambassador", "sponsorship", "influencer_campaign", "creator_collaboration",
                             "open_call", "creator_programme"})

_COMMERCIAL_WORDS = re.compile(
    r"\b(?:campaign|launch\w*|partner\w*|ambassador|sponsor\w*|collaborat\w*|influencer|creators?|marketing|"
    r"brand\s+film|ad\s+film|offer|sale|festive|unveil\w*|introduc\w*|activation)\b", re.IGNORECASE)

# Role cues (matched on the text before / after a brand mention inside one sentence).
_MKT = r"(?:creative|media|advertising|ad|digital|marketing|pr|public\s+relations|communications?|branding|social|" \
       r"influencer|integrated|full-service|independent|content|experiential|design)"
_AGENCY_AFTER = re.compile(rf"^\W{{0,3}}(?:,\s*)?(?:(?:a|an|the)\s+)?(?:[\w-]+\s+){{0,4}}{_MKT}\s+(?:[\w-]+\s+){{0,2}}"
                           rf"(?:agency|agencies|consultancy|firm|network)\b|^\W{{0,3}}(?:,\s*)?(?:the\s+)?"
                           rf"(?:agency|consultancy)\b", re.IGNORECASE)
_AGENCY_BEFORE = re.compile(rf"\b{_MKT}\s+(?:[\w-]+\s+){{0,2}}(?:agency|agencies)\s+(?:[\w-]+\s+){{0,2}}$",
                            re.IGNORECASE)
_AGENCY_WIN = re.compile(r"^\W{0,3}(?:,[^,]{0,80},\s*)?(?:has\s+|have\s+)?(?:bag\w*|secur\w*|win\w*|won|retain\w*|"
                         r"clinch\w*|bagged)\s+(?:[\w&,-]+\s+){0,8}(?:mandates?|account|business|duties|brief)\b",
                         re.IGNORECASE)
_APPOINTED_AS_AGENCY = re.compile(r"\b(?:appoint\w*|hir\w*|onboard\w*|selected|chose|chosen|award\w*)\s+(?:the\s+)?$",
                                  re.IGNORECASE)
_AGENCY_ROLE_AFTER = re.compile(r"^\W{0,3}(?:as\s+(?:its\s+|their\s+)?(?:\w+\s+){0,3}(?:partner|agency)|for\s+"
                                r"(?:[\w&,-]+\s+){0,8}(?:mandate|account|duties))", re.IGNORECASE)
_BENEFICIARY_BEFORE = re.compile(r"\bfor\s+(?:its\s+|the\s+|their\s+|his\s+|her\s+)?(?:[\w-]+\s+){0,3}$", re.IGNORECASE)
_SPONSOR_BEFORE = re.compile(r"\b(?:named|names|onboards?|onboarded|rop\w+\s+in|signs?|signed|announc\w+|appoint\w+|"
                             r"welcomes?|brings?\s+on(?:\s+board)?)\s+(?:[\w-]+\s+){0,5}$", re.IGNORECASE)
_SPONSOR_AFTER = re.compile(r"^\W{0,3}(?:as\s+)?(?:its\s+|their\s+|the\s+)?(?:official|title|associate|presenting|"
                            r"principal|co-powered|powered)\b", re.IGNORECASE)
_WITH_BEFORE = re.compile(r"\b(?:with|and\s+with|alongside|to)\s+(?:the\s+)?$", re.IGNORECASE)
_VENUE_BEFORE = re.compile(r"\b(?:at|in)\s+(?:the\s+)?$", re.IGNORECASE)
_VENUE_WORDS = re.compile(r"\b(?:held|hosted|venue|event|summit|arena|stadium|centre|center|festival|conclave)\b",
                          re.IGNORECASE)
_SUBJECT_PREFIX = re.compile(r"^(?:(?:the|a|an)\s+)?(?:[\w’'&.,-]+\s+){0,7}$", re.IGNORECASE)
_SUBJECT_BLOCKERS = re.compile(r"\b(?:with|for|by|of|at|from|to|on|has|have|had|is|was|said|says|named|names|"
                               r"appointed|signs|signed|onboards|after|following|while|as|in)\s*", re.IGNORECASE)
_CO_SUBJECT_BEFORE = re.compile(r"\band\s+$", re.IGNORECASE)
_CO_SUBJECT_AFTER = re.compile(r"^\s+and\s+[A-Z]", re.UNICODE)
_SENTENCE_SPLIT = re.compile(r"(?<=[.!?])\s+(?=[A-Z0-9\"“‘'(])")

# Explicit dates next to a signal.
_MONTHS = {m: i for i, m in enumerate(("january", "february", "march", "april", "may", "june", "july", "august",
                                       "september", "october", "november", "december"), 1)}
_MONTHS |= {m[:3]: i for m, i in list(_MONTHS.items())} | {"sept": 9}
_MON = r"(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|sept?(?:ember)?|" \
       r"oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)"
_DATE = rf"(?:(?P<d1>\d{{1,2}})(?:st|nd|rd|th)?\s+(?P<m1>{_MON})|(?P<m2>{_MON})\.?\s+(?P<d2>\d{{1,2}})(?:st|nd|rd|th)?)" \
        rf"(?:,?\s+(?P<y>20\d\d))?"
_RANGE = re.compile(rf"\bfrom\s+{_DATE}\s+(?:to|until|till|through|-|–)\s+(?P<end>(?:\d{{1,2}}(?:st|nd|rd|th)?"
                    rf"(?:\s+{_MON})?|{_MON}\.?\s+\d{{1,2}})(?:,?\s+(?P<y2>20\d\d))?)", re.IGNORECASE)
_ON = re.compile(rf"\b(?:on|from|starting|begins?|starts?|scheduled\s+for)\s+(?:\w+day,?\s+)?\(?{_DATE}", re.IGNORECASE)
_DEADLINE = re.compile(rf"\b(?:till|until|by|before|ends?\s+on|clos\w+\s+on|deadline\W+|last\s+date\W+)\s+{_DATE}",
                       re.IGNORECASE)


# ------------------------------------------------------------------------------------------ data
@dataclass(frozen=True)
class BrandForms:
    """Surface forms of one brand: display name + aliases (matched case-insensitively at word boundaries)."""
    name: str
    forms: tuple[str, ...]

    def pattern(self) -> re.Pattern | None:
        alts = sorted({f.strip() for f in self.forms if len(f.strip()) >= 2}, key=len, reverse=True)
        if not alts:
            return None
        body = "|".join(re.escape(a).replace(r"\ ", r"\s+") for a in alts)
        return re.compile(rf"(?<![\w&]){body}(?:’s|'s)?(?![\w&])", re.IGNORECASE)


@dataclass
class Classification:
    signal_type: str | None = None
    subtype: str | None = None
    strength: str = "none"
    brand_role: str = "incidental"
    explicit_open_call: bool = False
    quote: str | None = None
    quote_field: str | None = None
    quote_start: int | None = None
    event_date: datetime | None = None
    expires_at: datetime | None = None
    reasons: list[str] = field(default_factory=list)
    features: dict = field(default_factory=dict)
    uncertain: bool = False
    method: str = "rule"

    @property
    def meaningful(self) -> bool:
        return self.signal_type is not None and self.brand_role in ("primary", "co_primary") \
            and STRENGTH_RANK[self.strength] >= STRENGTH_RANK["moderate"]

    def as_dict(self) -> dict:
        d = asdict(self)
        for k in ("event_date", "expires_at"):
            d[k] = d[k].isoformat() if d[k] else None
        return d


@dataclass(frozen=True)
class Sentence:
    field: str        # title | summary
    start: int        # offset in the field
    text: str
    index: int        # 0 = title or first summary sentence


MAX_CONTENT_SENTENCES = 40
MAX_CONTENT_CHARS = 6000


def _split(field: str, text: str, limit: int | None = None) -> list[Sentence]:
    out, pos = [], 0
    for i, part in enumerate(_SENTENCE_SPLIT.split(text)):
        start = text.find(part, pos)
        if part.strip():
            out.append(Sentence(field, start, part, i))
            if limit is not None and len(out) >= limit:
                break
        pos = start + len(part)
    return out


def sentences(title: str, summary: str | None, content: str | None = None) -> list[Sentence]:
    """Title, summary sentences and (Phase 15C) the first sentences of the extracted article text. Content
    sentences are never 'lead' sentences, so a signal found only there is at most moderate."""
    out = [Sentence("title", 0, title, 0)] if title and title.strip() else []
    if summary:
        out += _split("summary", summary)
    if content:
        out += _split("content", content[:MAX_CONTENT_CHARS], MAX_CONTENT_SENTENCES)
    return out


def input_hash(title: str, summary: str | None, brand: BrandForms, others: list[BrandForms], source: str,
               published_at: datetime | None, version: str, content_hash: str | None = None) -> str:
    payload = json.dumps({"t": title, "s": summary or "", "c": content_hash, "b": [brand.name, sorted(brand.forms)],
                          "o": sorted(o.name for o in others), "src": source,
                          "p": published_at.isoformat() if published_at else None, "v": version}, sort_keys=True)
    return hashlib.sha256(payload.encode()).hexdigest()


# ------------------------------------------------------------------------------------------ roles
def _is_publisher(brand: BrandForms, source_name: str) -> bool:
    src = normalize_name(source_name)
    return any(n and (n == src or f" {n} " in f" {src} ") for n in (normalize_name(f) for f in brand.forms)
               if len(n) >= 3)


def role_in_sentence(text: str, ms: int, me: int, verb_start: int | None, other_spans: list[tuple[int, int]]) -> str:
    """Role of the brand mention [ms, me) relative to the signal verb starting at verb_start (None = no signal)."""
    before, after = text[:ms], text[me:]
    if _AGENCY_WIN.match(after) or _AGENCY_AFTER.match(after) or _AGENCY_BEFORE.search(before):
        return "agency"
    if _SPONSOR_BEFORE.search(before) and _SPONSOR_AFTER.match(after):
        return "primary:sponsor"
    if _APPOINTED_AS_AGENCY.search(before) and _AGENCY_ROLE_AFTER.match(after):
        return "agency"
    if verb_start is not None and ms > verb_start and _BENEFICIARY_BEFORE.search(before):
        return "primary:beneficiary"
    if _VENUE_BEFORE.search(before) and _VENUE_WORDS.search(text):
        return "venue"
    if verb_start is None:
        return "incidental"
    if ms > verb_start and _WITH_BEFORE.search(before):
        return "partner"
    if ms > verb_start:
        return "incidental"
    # subject: short, clause-free text before the mention and no other brand between it and the verb
    if not _SUBJECT_PREFIX.match(before) or _SUBJECT_BLOCKERS.search(before):
        if not _CO_SUBJECT_BEFORE.search(before):
            return "incidental"
    between = text[me:verb_start]
    if len(between.split()) > 14 or re.search(r"[;:]|\bsaid\b", between):
        return "incidental"
    for s_, e_ in other_spans:  # "X onboards Y as its official partner": X is the sponsored property
        if me <= s_ < verb_start and _SPONSOR_BEFORE.search(text[:s_]) and _SPONSOR_AFTER.match(text[e_:]):
            return "partner"
    if any(me <= s < verb_start for s, _ in other_spans):
        # "Canva partners with YouTube" (other brand after the verb) is fine; another brand between us and the verb
        # is the real subject unless we are co-subjects ("Nike and SKIMS bring ...")
        if not _CO_SUBJECT_AFTER.match(text[me:]):
            return "incidental"
    if _CO_SUBJECT_BEFORE.search(before) or _CO_SUBJECT_AFTER.match(text[me:]):
        return "co_primary"
    return "primary"


# ------------------------------------------------------------------------------------------ dates
def _mk(day: str, month: str, year: str | None, ref: datetime) -> datetime | None:
    try:
        m = _MONTHS[month.lower().rstrip(".")[:3] if month.lower()[:4] != "sept" else "sept"]
        d = int(day)
        y = int(year) if year else ref.year
        out = datetime(y, m, d, tzinfo=UTC)
    except (KeyError, ValueError):
        return None
    if not year and out < ref - timedelta(days=180):
        out = out.replace(year=out.year + 1)
    return out


def _date(match: re.Match, ref: datetime) -> datetime | None:
    g = match.groupdict()
    if g.get("d1"):
        return _mk(g["d1"], g["m1"], g.get("y"), ref)
    if g.get("d2"):
        return _mk(g["d2"], g["m2"], g.get("y"), ref)
    return None


def extract_dates(text: str, ref: datetime) -> tuple[datetime | None, datetime | None]:
    """(event_date, expires_at) stated explicitly in the sentence, else (None, None)."""
    m = _RANGE.search(text)
    if m:
        start = _date(m, ref)
        end_txt = m.group("end")
        em = re.match(rf"(?P<d>\d{{1,2}})(?:st|nd|rd|th)?(?:\s+(?P<m>{_MON}))?|(?P<m2>{_MON})\.?\s+(?P<d2>\d{{1,2}})",
                      end_txt, re.IGNORECASE)
        end = None
        if start is not None and em:
            month = em.group("m") or em.group("m2")
            day = em.group("d") or em.group("d2")
            year = m.group("y2") or m.group("y")
            end = _mk(day, month, year, ref) if month else _mk(day, start.strftime("%b"), year or str(start.year), ref)
        if start and end and end < start:
            end = None
        return start, end
    event_date = expires = None
    deadline = _DEADLINE.search(text)
    if deadline:
        expires = _date(deadline, ref)
    for m in _ON.finditer(text):
        if deadline and deadline.start() <= m.start() < deadline.end() or \
                re.search(r"(?:clos\w*|ends?|deadline|until|till)\s*$", text[:m.start()], re.IGNORECASE):
            continue
        event_date = _date(m, ref)
        break
    return event_date, expires


# ------------------------------------------------------------------------------------------ classify
def classify(title: str, summary: str | None, brand: BrandForms, others: list[BrandForms], *, source_name: str,
             published_at: datetime | None, mention_spans: dict[str, list[tuple[int, int]]] | None = None,
             content: str | None = None) -> Classification:
    """mention_spans: NER/matcher offsets of this brand per field ('title' / 'summary'), added to name matches."""
    ref = published_at or datetime.now(UTC)
    result = Classification()
    if _is_publisher(brand, source_name):
        result.brand_role = "publisher"
        result.reasons.append("brand_is_publisher")
        return result
    pattern = brand.pattern()
    other_patterns = [p for p in (o.pattern() for o in others) if p is not None]
    commentary = bool(_COMMENTARY_TITLE.search(title or ""))
    if commentary:
        result.features["commentary_title"] = True
    title_has_brand = False
    candidates: list[tuple] = []
    roles_seen: list[str] = []
    non_signal_reasons: set[str] = set()
    commercial_near_brand = False

    for sent in sentences(title, summary, content):
        spans = [(m.start(), m.end()) for m in pattern.finditer(sent.text)] if pattern else []
        for fs, fe in (mention_spans or {}).get(sent.field, []):
            if sent.start <= fs and fe <= sent.start + len(sent.text):
                span = (fs - sent.start, fe - sent.start)
                if not any(a <= span[0] < b for a, b in spans):
                    spans.append(span)
        all_other = [(m.start(), m.end()) for p in other_patterns for m in p.finditer(sent.text)]
        # a mention inside a LONGER mention of another linked brand belongs to that brand
        # ("Hungama" inside "Hungama Digital Media Entertainment")
        spans = [(a, b) for a, b in spans if not any(o1 <= a and b <= o2 and (o2 - o1) > (b - a) for o1, o2 in all_other)]
        if not spans:
            continue
        spans.sort()
        if sent.field == "title":
            title_has_brand = True
        others_spans = [(a, b) for a, b in all_other if not any(x <= a < y for x, y in spans)]
        if _COMMERCIAL_WORDS.search(sent.text):
            commercial_near_brand = True
        matched_any = False
        for pat in PATTERNS:
            for vm in pat.regex.finditer(sent.text):
                verb = vm.start()
                # roles are judged against the pattern start; a mention inside the match counts as before it
                for ms, me in spans:
                    raw = _role_inside_match(sent.text, ms, me, others_spans) if verb <= ms < vm.end() else \
                        role_in_sentence(sent.text, ms, me, verb, others_spans)
                    role, _, basis = raw.partition(":")
                    roles_seen.append(role)
                    if role in ("primary", "co_primary"):
                        matched_any = True
                        candidates.append((pat, sent, role, basis or "subject"))
                break  # first occurrence of each pattern per sentence is enough
        if not matched_any:
            for ms, me in spans:
                roles_seen.append(role_in_sentence(sent.text, ms, me, None, others_spans).partition(":")[0])
        if _APPOINTMENT.search(sent.text) and sent.field == "title":
            non_signal_reasons.add("appointment_or_executive_move")
        if _CORPORATE.search(sent.text) and sent.field == "title":
            non_signal_reasons.add("corporate_news")

    result.features.update({"brand_in_title": title_has_brand, "roles_seen": sorted(set(roles_seen)),
                            "ruleset": RULESET})
    if not candidates:
        result.brand_role = _dominant_role(roles_seen)
        result.reasons += sorted(non_signal_reasons) or []
        if result.brand_role in ("agency", "partner", "parent", "venue", "publisher"):
            result.reasons.append(f"brand_role_{result.brand_role}")
        elif not roles_seen:
            result.reasons.append("brand_not_found_in_text")
        else:
            result.reasons.append("no_signal_pattern")
        if commercial_near_brand and result.brand_role in ("primary", "co_primary", "incidental") \
                and "appointment_or_executive_move" not in non_signal_reasons:
            result.strength = "weak"
            result.uncertain = title_has_brand  # an LLM may look at it (bounded; never above moderate)
        return result

    # appointment titles: ambassador / sponsorship patterns still count ("names X as brand ambassador")
    if "appointment_or_executive_move" in non_signal_reasons:
        candidates = [c for c in candidates if c[0].subtype in ("ambassador", "sponsorship", "agency_mandate")]
        if not candidates:
            result.brand_role = "primary"
            result.reasons.append("appointment_or_executive_move")
            return result

    def strength_of(c) -> str:
        pat, sent, role, _basis = c
        s = pat.strength
        lead = sent.field == "title" or (sent.field == "summary" and sent.index == 0)
        if not lead or not title_has_brand:
            s = "moderate" if s == "strong" else s
        if pat.signal_type in CONTEXT_SIGNALS or pat.subtype in MODERATE_ONLY_SUBTYPES:
            s = "moderate" if s == "strong" else s
        if commentary:
            s = "moderate" if s == "strong" else s
        return s

    best = max(candidates, key=lambda c: (STRENGTH_RANK[strength_of(c)], SIGNAL_PRIORITY.get(c[0].signal_type, 0),
                                          c[1].field == "title", -c[1].start))
    pat, sent, role, basis = best
    result.features["role_basis"] = basis
    result.signal_type, result.subtype = pat.signal_type, pat.subtype
    result.strength = strength_of(best)
    result.brand_role = role
    result.explicit_open_call = pat.open_call
    result.quote, result.quote_field, result.quote_start = sent.text.strip(), sent.field, \
        sent.start + (len(sent.text) - len(sent.text.lstrip()))
    result.event_date, result.expires_at = extract_dates(sent.text, ref)
    audience, relevance, cues = assess(title, summary, content, sent.text, pat, result.explicit_open_call)
    result.features.update({"audience": audience, "marketing_relevance": relevance, "relevance_cues": cues})
    if audience == "business":
        result.features["business_audience"] = True
    result.reasons.append(f"{pat.signal_type}:{pat.subtype}")
    if relevance == "unlikely":
        result.reasons.append("not_creator_marketing_activity")
    if commentary:
        result.reasons.append("commentary_or_interview_capped")
    if not title_has_brand:
        result.reasons.append("brand_not_in_title")
    result.reasons += sorted(non_signal_reasons - {"appointment_or_executive_move"})
    result.features["alternatives"] = sorted({f"{c[0].signal_type}:{c[0].subtype}" for c in candidates})
    return result


def _hits(rx: re.Pattern, *texts: str | None) -> list[str]:
    found: list[str] = []
    for t in texts:
        for m in rx.finditer(t or ""):
            w = m.group(0).lower()
            if w not in found:
                found.append(w)
    return found[:6]


def assess(title: str, summary: str | None, content: str | None, quote: str, pat: Pattern,
           open_call: bool) -> tuple[str, str, dict]:
    """(audience, marketing_relevance, cues) for a meaningful signal. Audience: consumer | business | mixed |
    unknown. Relevance: direct (creators / ambassadors / sponsorship are part of the activity), plausible (consumer
    or marketer-facing activity brands often promote with creators), unlikely (operational updates, industrial or
    corporate-finance activity). The quote and the title decide relevance; the article body only adds creator and
    audience cues, so a stray word deep in the text cannot turn operational news into marketing."""
    head = f"{title or ''} {quote}"
    body = f"{summary or ''} {(content or '')[:MAX_CONTENT_CHARS]}"
    creator = _hits(_CREATOR_CUES, head, body)
    consumer = _hits(_CONSUMER_CUES, head, body)
    business = _hits(_BUSINESS_CUES, head, summary)
    industrial = _hits(_INDUSTRIAL_CUES, head)
    operational = _hits(_OPERATIONAL_CUES, head)
    consumer_head = _hits(_CONSUMER_CUES, head)  # who the ACTIVITY (title / quote) is described as serving
    if business and not consumer_head:
        audience = "business"  # consumer words elsewhere in the article ("their customers") do not make it mixed
    elif consumer_head and (business or industrial):
        audience = "mixed"
    elif consumer or pat.subtype in DIRECT_SUBTYPES or pat.signal_type == "seasonal_promotion":
        audience = "consumer"
    elif industrial:
        audience = "business"
    else:
        audience = "unknown"
    if open_call or pat.subtype in DIRECT_SUBTYPES or (pat.signal_type == "marketing_campaign" and _hits(_CREATOR_CUES, head)):
        relevance = "direct"
    elif operational and not _hits(_CREATOR_CUES, head):
        relevance = "unlikely"
    elif industrial and not consumer:
        relevance = "unlikely"
    elif pat.signal_type in CONTEXT_SIGNALS and audience not in ("consumer", "mixed"):
        relevance = "unlikely"
    else:
        relevance = "plausible"
    return audience, relevance, {"creator": creator, "consumer": consumer[:4], "business": business,
                                 "industrial": industrial, "operational": operational}


def _role_inside_match(text: str, ms: int, me: int, others: list[tuple[int, int]]) -> str:
    """The mention sits inside the matched phrase ("brand ambassador for Curlsense", "Faces of Nykaa")."""
    before = text[:ms]
    if _BENEFICIARY_BEFORE.search(before) or re.search(r"\bof\s+$", before, re.IGNORECASE):
        return "primary:beneficiary"
    if _WITH_BEFORE.search(before):
        return "partner"
    return "incidental"


_ROLE_ORDER = ("agency", "partner", "parent", "venue", "publisher", "primary", "co_primary", "incidental")


def _dominant_role(roles: list[str]) -> str:
    for r in _ROLE_ORDER:
        if r in roles:
            return r
    return "incidental"


def resolve_article_roles(results: dict) -> None:
    """Per article, after every linked brand was classified. When one brand owns a sentence's signal as
    beneficiary ("The Curl Nation signs X as ambassador for Curlsense") or as the named sponsor ("SC Delhi has
    named Be10X as its official AI partner"), the subject of that same sentence is the parent/operator or the
    sponsored property, not the responsible brand."""
    owners = {(c.quote_field, c.quote_start): (bid, c.features.get("role_basis"))
              for bid, c in results.items() if c.meaningful and c.features.get("role_basis") in ("beneficiary", "sponsor")}
    for bid, c in results.items():
        if not c.meaningful or c.features.get("role_basis") in ("beneficiary", "sponsor"):
            continue
        owner = owners.get((c.quote_field, c.quote_start))
        if owner and owner[0] != bid:
            c.brand_role = "parent" if owner[1] == "beneficiary" else "partner"
            c.reasons.append("signal_belongs_to_another_brand")
