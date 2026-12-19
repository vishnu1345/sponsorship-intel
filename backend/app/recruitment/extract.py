"""Deterministic extraction of creator-recruitment facts from ONE page's visible text (MS2). Rules first; a bounded model
(app.recruitment.llm) may only fill unknowns afterwards and is validated against the same rules.

Principles: every extracted fact keeps the verbatim sentence it came from; missing information stays None/empty
(never guessed); `paid` needs an explicit, un-hedged, un-negated payment statement in a collaboration context; a reachable
application form alone proves nothing about compensation or about an active campaign. All page text is untrusted data
and is only ever matched against regexes here."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from urllib.parse import urlsplit

from app.recruitment.pagetext import PageText, https_url
from app.signals.rules import extract_dates

CREATOR = re.compile(r"\b(content creators?|creators?|influencers?|ugc|bloggers?|youtubers?|instagrammers?|(?:brand )?ambassadors?|"
                     r"affiliates?|micro-?influencers?|nano-?influencers?|vloggers?|reviewers?)\b", re.I)
CALL = re.compile(r"\b(looking for|(?:we(?:'|’)?re|we are) (?:looking|seeking|hiring|inviting|searching|recruiting|onboarding)|seeking|"
                  r"calling (?:all|for)|call for|invit\w+|wanted|apply (?:now|here|today|to|below)|applications? (?:are |is )?(?:now )?(?:open|invited)|"
                  r"open for applications|join (?:our|the|us)|become (?:a|an|our)|partner(?:ing)? with us|collab(?:orate)? with us|"
                  r"work with us|submit your|sign up|register (?:now|here|as)|want to (?:work|collaborate|partner)|recruit\w*|onboard\w*|"
                  r"apply (?:as|for)|work with (?:our brand|our team)|collab request)\b", re.I)
AMBASSADOR = re.compile(r"\b(?:brand )?ambassador (?:program(?:me)?|network|squad|community)|become (?:a|an|our) (?:brand )?ambassador|brand ambassadors?\b", re.I)
AFFILIATE = re.compile(r"\baffiliate (?:program(?:me)?|partner(?:s|ship)?|network)\b", re.I)
JOBLIKE = re.compile(r"\b(full[- ]time|part[- ]time|salary|ctc|years? of experience|intern(?:ship)?\b|job description|"
                     r"(?:social media|influencer marketing|marketing|content) (?:manager|executive|specialist|associate|lead|head)|"
                     r"we(?:'|’)?re hiring (?:a|an)\b|reporting to)\b", re.I)
AGENCY = re.compile(r"\b(influencer marketing (?:agency|platform|company)|(?:digital|social media|marketing|creative|pr) agency|"
                    r"talent management|creator (?:network|marketplace|platform)|influencer (?:network|marketplace|platform)|"
                    r"on behalf of (?:our |a |the )?(?:clients?|brands?)|(?:one of )?our (?:clients?|brand partners?)\b|for (?:a|one of our) (?:leading |top )?(?:fmcg|d2c|beauty|fashion|tech)[\w\s-]{0,20}brand)", re.I)
UNDISCLOSED = re.compile(r"\b(?:one of our (?:clients?|brands?)|our client\b|a (?:leading|top|popular|well[- ]known) [\w\s-]{0,25}brand\b|"
                         r"(?:confidential|undisclosed) (?:brand|client))", re.I)

PAID = re.compile(r"\b(paid (?:collab\w*|campaigns?|partnerships?|opportunit\w+|gigs?|promotions?|projects?|brand deals?|content|posts?|reels?|ugc|work|assignments?)|"
                  r"(?:we|brands?|our brand partners?) (?:will )?pay\b|get(?:ting)? paid|you(?:'|’)?ll be paid|earn (?:money|(?:up to )?(?:₹|rs\.?|inr|usd|\$)\s?\d)|"
                  r"(?:₹|rs\.?|inr|usd|\$)\s?\d[\d,.]*\s?(?:k|lakhs?|lacs?)?\s*(?:per|/|for (?:each|every|a))\s*(?:reel|video|post|story|deliverable|campaign|month|collab\w*)|"
                  r"honorarium|remuneration|stipend|monetary compensation|monetary reward|cash payment|fixed fee)", re.I)
NOT_PAID = re.compile(r"\b(unpaid|non[- ]paid|no (?:monetary |financial |cash )?(?:compensation|payment|remuneration|fee)|not (?:a )?paid|"
                      r"without (?:any )?(?:payment|compensation)|barter only|collab only|doesn(?:'|’)t pay|do not pay|free of cost)", re.I)
GIFT = re.compile(r"\b(barter|gifted|gifting|free products?|free samples?|complimentary|pr (?:box|package|kit|hamper)|product seeding|"
                  r"in exchange for (?:an? |your )?(?:honest )?(?:review|post|content|reel|video|feedback)|receive (?:our |free )?products?)", re.I)
COMMISSION = re.compile(r"\b(commission|earn (?:up to )?\d+(?:\.\d+)?\s?%|\d+(?:\.\d+)?\s?% (?:commission|of (?:each )?sale)|(?:per|for each|for every) (?:sale|conversion|order|lead)|referral (?:fee|bonus|reward))", re.I)
REVSHARE = re.compile(r"\brev(?:enue)?[- ]?share\b", re.I)
HEDGE = re.compile(r"\b(may|might|could|sometimes|occasionally|depending on|at our discretion|if applicable|possible|potentially|subject to)\b", re.I)
PAID_CONTEXT = re.compile(r"\b(collab\w*|campaigns?|partnerships?|creators?|influencers?|posts?|reels?|videos?|opportunit\w+|content|gigs?|projects?|brand deals?|ugc|stories|story|assignments?|ambassadors?)\b", re.I)

CLOSED = re.compile(r"\b(applications? (?:are |is )?(?:now |currently )?closed|no longer (?:accepting|open)|(?:has|have) (?:now )?(?:closed|ended)|"
                    r"registrations? (?:are )?closed|campaign (?:has )?(?:ended|concluded)|(?:opportunity|campaign|program(?:me)?) (?:is|has) (?:closed|ended|expired)|"
                    r"not (?:currently )?accepting (?:new )?applications|stay tuned for (?:the )?next)", re.I)
PROMPT_INSTRUCTION = re.compile(r"ignore (?:all |any |the |your )?(?:previous |prior )?(?:rules|instructions)|"
                                r"^(?:system|assistant|developer):|(?:mark|classify|report|label) (?:this|the signal) as", re.I)
OPEN = re.compile(r"\b(?:applications? (?:are |is )?(?:now |currently )?open|open for applications|currently (?:looking|recruiting|seeking|accepting))\b", re.I)
EXCHANGE = re.compile(r"\b(?:barter|in exchange for|in return for|product[- ]for[- ]content)\b", re.I)
PAY_TO_JOIN = re.compile(r"\b(?:you pay|pay (?:us|a fee)|registration fee|application fee|membership fee|"
                         r"no upfront|(?:paid|cash) or (?:gifted|barter)|commission[- ]only)\b", re.I)
EDITORIAL_TITLE = re.compile(r"\bbrands? (?:that|which) (?:collaborat\w*|work|partner)|"
                             r"\b(?:top|best|\d+) (?:[\w-]+ ){0,4}brands\b|\bcreator guide\b", re.I)
EDITORIAL_PATH = re.compile(r"/(?:blog|journal|guides?|resources?)(?:/|$)", re.I)
CITATION = re.compile(r"\bpress release\b|\bbrand website, checked\b|\baccording to\b", re.I)
REPORTING = re.compile(r"\b(?:press release|originally published|originally appeared|reported by|according to|"
                       r"newsdesk|staff reporter|advertorial|provided by)\b", re.I)
FIRST_PERSON = re.compile(r"\b(?:we (?:are|invite|want|seek|welcome|work)|we['’]re|our (?:program|programme|community|team|"
                          r"creator|brand|client|ambassador|affiliate)|(?:with|join|contact) us)\b", re.I)
EVERGREEN = re.compile(r"\b(always open|rolling (?:basis|applications?)|open (?:all year|year[- ]round)|ongoing applications|anytime|"
                       r"join (?:our|the) (?:creator|ambassador|affiliate|influencer|brand ambassador|partner) (?:program(?:me)?|community|network|squad|club)|"
                       r"become (?:a|an|our) (?:brand )?(?:ambassador|affiliate|creator partner|partner)|applications? (?:are )?always open)\b", re.I)
DEADLINE_CUE = re.compile(r"\b(deadline|apply by|last date|applications? (?:close|end)|closes?|closing|until|before|by)\b", re.I)
REQ_CUE = re.compile(r"\b(min(?:imum)?|at least|should|must|need|require\w*|eligib\w*|criteria|having|have|with|above|over|more than|\d\s?\+)\b", re.I)
NO_FOLLOWER_MINIMUM = re.compile(r"\b(?:no (?:follower minimum|minimum (?:number of )?followers?|"
                                 r"minimum follower count)|no minimum audience size)\b", re.I)
OUR_FOLLOWERS = re.compile(r"\b(?:our|we have|we(?:'|’)?ve|community of|join (?:our )?)\s*\d[\d,.]*\s?[kmKM]?\+?\s*(?:followers|community|creators|members)", re.I)

_NUM = r"(\d[\d,]*(?:\.\d+)?)\s*(k|m|lakhs?|lacs?|million|thousand)?"
FOLLOWERS = re.compile(rf"(?:(?:min(?:imum)?|at least|over|above|more than|atleast)\s*)?{_NUM}\s*\+?\s*(?:[a-z]+\s+)?(?:followers|subscribers|following)\b", re.I)
FOLLOWERS_AFTER = re.compile(rf"\b(?:followers|subscribers|following)\s*(?:of|:|-)?\s*(?:(?:min(?:imum)?|at least|over|above|more than)\s*)?{_NUM}", re.I)
DELIVERABLE = re.compile(r"\b(\d+|one|two|three|four|five|six)\s*(?:x\s*)?(reels?|videos?|posts?|stories|story|shorts|blogs?(?: posts?)?|unboxing videos?)\b", re.I)
_WORDNUM = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6}
PLATFORMS = {"instagram": re.compile(r"\b(instagram|insta|reels?)\b", re.I), "youtube": re.compile(r"\b(youtube|yt)\b", re.I),
             "tiktok": re.compile(r"\btiktok\b", re.I), "facebook": re.compile(r"\bfacebook\b", re.I),
             "linkedin": re.compile(r"\blinkedin\b", re.I), "x": re.compile(r"\b(?:twitter|x\.com)\b", re.I)}
NICHES = {"beauty": r"beauty|skin ?care|makeup|cosmetics?|haircare|grooming", "fashion": r"fashion|apparel|clothing|streetwear|ethnic wear|style",
          "fitness": r"fitness|gym|workout|yoga|athleisure|nutrition|supplements?", "technology": r"tech(?:nology)?\b|gadgets?|smartphones?|laptops?|electronics|apps?\b|software|gaming gear",
          "food": r"food|recipes?|cooking|snacks?|beverages?", "travel": r"travel|hotels?|trips?", "gaming": r"gaming|gamers?|esports",
          "finance": r"finance|fintech|investing|credit cards?|insurance", "education": r"education|edtech|learning|courses?",
          "lifestyle": r"lifestyle|home decor|décor", "health_wellness": r"wellness|health|ayurved\w*", "parenting": r"parenting|mom|baby|kids",
          "automotive": r"automotive|cars?\b|bikes?\b|motorcycles?", "sports": r"sports?|cricket|football", "photography": r"photograph\w*|cameras?",
          "entertainment": r"entertainment|movies?|music"}
NICHE_RE = {k: re.compile(rf"\b(?:{v})", re.I) for k, v in NICHES.items()}
COUNTRIES = {"India": re.compile(r"\b(india|indian|mumbai|delhi|bengaluru|bangalore|hyderabad|chennai|pune|kolkata)\b", re.I),
             "United States": re.compile(r"\b(usa|united states|u\.s\.)\b", re.I), "United Kingdom": re.compile(r"\b(uk|united kingdom)\b", re.I),
             "UAE": re.compile(r"\b(uae|dubai|abu dhabi)\b", re.I)}
APPLY_ANCHOR = re.compile(r"\b(apply|application|join|sign ?up|register|collab|become|partner|submit|get started|work with us)\b", re.I)
APPLY_HOST = re.compile(r"(forms\.gle|docs\.google\.com/forms|typeform\.com|airtable\.com|tally\.so|jotform|forms\.office|surveymonkey|notion\.site|hubspot|zfrmz|formstack|monday\.com)", re.I)
APPLY_PATH = re.compile(r"/(apply|application|join|collab\w*|creator\w*|influencer\w*|ambassador\w*|affiliate\w*|partner\w*|ugc|become\w*)(?:[/?#-]|$)", re.I)
PATH_HINT = APPLY_PATH
NON_OFFICIAL = ("instagram.com", "facebook.com", "linkedin.com", "youtube.com", "youtu.be", "tiktok.com", "twitter.com", "x.com",
                "reddit.com", "quora.com", "pinterest.com", "medium.com", "substack.com", "wordpress.com", "blogspot.com", "linktr.ee",
                "notion.site", "notion.so", "forms.gle", "docs.google.com", "typeform.com", "airtable.com", "tally.so", "naukri.com",
                "indeed.com", "glassdoor.com", "internshala.com", "wikipedia.org", "telegram.org", "t.me", "whatsapp.com", "github.com")
GENERIC_TITLE = re.compile(r"\b(creators?|influencers?|ambassadors?|affiliates?|program(?:me)?|collab\w*|partner\w*|join|apply|careers?|become|"
                           r"home|welcome|official|website|online|shop|store|buy|work with|about|contact|ugc|opportunit\w+|campaign)\b", re.I)
_SLD = {"co", "com", "org", "net", "gov", "ac", "edu"}
_FORM_HOSTS = ("forms.gle", "typeform.com", "airtable.com", "tally.so", "jotform.com", "forms.office.com",
               "surveymonkey.com", "forms.office.net", "jotform.io")
_SENT = re.compile(r"(?<=[.!?])\s+(?=[A-Z0-9₹\"“(])|\n+")


def sentences(text: str) -> list[str]:
    out = []
    for part in _SENT.split("\n".join(line for line in text.splitlines() if not PROMPT_INSTRUCTION.search(line))):
        part = " ".join(part.split())
        if PROMPT_INSTRUCTION.search(part):
            continue
        if 12 <= len(part) <= 600:
            out.append(part)
        elif len(part) > 600:
            out.append(part[:600])
    return out


def registrable(host: str) -> str:
    labels = host.lower().strip(".").removeprefix("www.").split(".")
    if len(labels) >= 3 and labels[-2] in _SLD and len(labels[-1]) == 2:
        return ".".join(labels[-3:])
    return ".".join(labels[-2:]) if len(labels) >= 2 else host.lower()


def is_official_host(host: str) -> bool:
    reg = registrable(host)
    return not any(reg == d or reg.endswith("." + d) for d in NON_OFFICIAL)


def parse_count(num: str, unit: str | None) -> int | None:
    try:
        n = float(num.replace(",", ""))
    except ValueError:
        return None
    mult = {"k": 1_000, "thousand": 1_000, "m": 1_000_000, "million": 1_000_000, "lakh": 100_000, "lakhs": 100_000,
            "lac": 100_000, "lacs": 100_000}.get((unit or "").lower(), 1)
    v = n * mult
    return int(v) if 0 <= v <= 500_000_000 else None


@dataclass
class Finding:
    recruitment: bool = False
    signal_type: str = "direct_creator_recruitment"
    collaboration_type: str = "creator_collaboration"
    client_brand_name: str | None = None
    client_brand_quote: str | None = None
    publisher_role: str = "brand"           # brand | agency
    subject_name: str | None = None
    name_source: str | None = None
    subject_domain: str | None = None
    official: bool = False
    availability_quote: str | None = None
    quote: str | None = None                 # the key recruitment sentence (verbatim)
    compensation_type: str = "unspecified"
    compensation_basis: str | None = None
    compensation_quote: str | None = None
    platforms: list[str] = field(default_factory=list)
    categories: list[str] = field(default_factory=list)
    countries: list[str] = field(default_factory=list)
    min_followers: int | None = None
    followers_quote: str | None = None
    deliverables: list[str] = field(default_factory=list)
    deliverables_quote: str | None = None
    deadline: datetime | None = None
    deadline_quote: str | None = None
    application_url: str | None = None
    application_quote: str | None = None
    availability: str = "ambiguous"
    reasons: list[str] = field(default_factory=list)
    intent_score: int = 0
    brand_undisclosed: bool = False
    unknowns: list[str] = field(default_factory=list)

    @property
    def requirement_quotes(self) -> list[str]:
        seen: list[str] = []
        for q in (self.followers_quote, self.deliverables_quote):
            if q and q not in seen:
                seen.append(q)
        return seen


def classify_compensation(sents: list[str]) -> tuple[str, str | None, str | None, list[str]]:
    """(type, basis, quote, reasons). paid only from an explicit, un-hedged, un-negated statement in a collaboration
    sentence; hedged mentions are `unknown`; no statement is `unspecified`."""
    sents = [s for s in sents if not s.endswith("?") and not CITATION.search(s)]
    for s in sents:
        if re.search(r"\b(?:barter (?:or|and|&) paid|paid (?:or|and|&) barter)\b", s, re.I) or (
            PAID.search(s) and (EXCHANGE.search(s) or (GIFT.search(s) and COMMISSION.search(s)))
        ):
            return "unknown", None, s, ["multiple_compensation_tracks"]
    reasons: list[str] = []
    paid_hit = hedged = None
    negated = any(NOT_PAID.search(s) and PAID_CONTEXT.search(s) for s in sents)
    for s in sents:
        if PAID.search(s) and PAID_CONTEXT.search(s):
            if NOT_PAID.search(s) or PAY_TO_JOIN.search(s) or COMMISSION.search(s) or EXCHANGE.search(s):
                reasons.append("paid_negated_or_conditional")
            elif HEDGE.search(s):
                hedged = hedged or s
            else:
                paid_hit = paid_hit or s
    if paid_hit and not negated:
        return "paid", "explicit_statement", paid_hit, reasons
    exchange = next((s for s in sents if GIFT.search(s) and EXCHANGE.search(s) and not HEDGE.search(s)), None)
    if exchange:
        return "barter", None, exchange, reasons
    gift = next((s for s in sents if GIFT.search(s) and not HEDGE.search(s)
                 and not re.search(r"\b(?:no|not|without|paid)\b", s, re.I)), None)
    if gift:
        return "gifted", None, gift, reasons
    rev = next((s for s in sents if REVSHARE.search(s) and not HEDGE.search(s)), None)
    if rev:
        return "revenue_share", None, rev, reasons
    aff = next((s for s in sents if COMMISSION.search(s) and not HEDGE.search(s)
                and not re.search(r"\b(?:no|not|without)\b", s, re.I)), None)
    if aff:
        return "affiliate_commission", None, aff, reasons
    if hedged:
        return "unknown", None, hedged, reasons + ["paid_hedged"]
    return "unspecified", None, None, reasons + (["stated_unpaid"] if negated else [])


def choose_name(page: PageText, host: str, official: bool) -> tuple[str | None, str | None]:
    if not official:
        return None, None
    cands: list[tuple[str, str]] = []
    if page.site_name:
        cands.append((page.site_name, "site_name"))
    cands += [(n, "org_jsonld") for n in page.org_names]
    if page.title:
        for seg in re.split(r"\s[|\-–—:·]\s|\s[|–—·]\s?", page.title):
            seg = seg.strip()
            if 2 <= len(seg) <= 60 and not GENERIC_TITLE.search(seg) and len(seg.split()) <= 4:
                cands.append((seg, "title_segment"))
    label = registrable(host).split(".")[0].replace("-", " ")
    if len(label) >= 3:
        cands.append((label.title(), "domain_label"))
    for name, src in cands:
        name = " ".join(name.split())
        if 2 <= len(name) <= 80 and not GENERIC_TITLE.fullmatch(name.lower()):
            return name, src
    return None, None


def _application(page: PageText, final_url: str, recruitment_quote: str) -> tuple[str | None, str | None]:
    matches = []
    publisher = registrable(urlsplit(final_url).hostname or "")
    for label, href in page.links:
        parts = urlsplit(href)
        host = parts.hostname or ""
        form = any(host == domain or host.endswith("." + domain) for domain in _FORM_HOSTS)
        form |= host == "docs.google.com" and parts.path.startswith("/forms/")
        page_host = urlsplit(final_url).hostname or ""
        same_site = host.removeprefix("www.") == page_host.removeprefix("www.") or host == publisher
        if not href or href == final_url or not APPLY_ANCHOR.search(label) or PROMPT_INSTRUCTION.search(label):
            continue
        if form or (same_site and APPLY_PATH.search(parts.path)):
            matches.append((not form, href, label))
    if matches:
        _, href, label = min(matches)
        return href, label
    if page.has_form:
        call = next((s for s in sentences(page.text)
                     if re.match(r"(?:apply|submit|fill (?:out|in))\b", s, re.I) and not s.endswith("?")), recruitment_quote)
        return https_url(final_url), call
    return None, None


def supported_deadline(sentence: str, reference: datetime) -> datetime | None:
    # A bare date with no year is not stable across a year-end recheck.
    if DEADLINE_CUE.search(sentence) and re.search(r"\b20\d\d\b", sentence):
        return extract_dates(sentence, reference)[1]
    return None


def classify_availability(f: Finding, page: PageText, recruitment_sentences: list[str],
                          now: datetime, published: datetime | None) -> None:
    sents = sentences(page.text)
    closed = next((s for s in sents if CLOSED.search(s)), None)
    ever = next((s for s in recruitment_sentences + sents if EVERGREEN.search(s)), None)
    opened = next((s for s in sents if OPEN.search(s)), None)
    if closed:
        availability, reason, quote = "expired", "closed_statement", closed
    elif f.deadline is not None:
        active = f.deadline > now
        availability, reason, quote = (
            "active_campaign" if active else "expired", "deadline_future" if active else "deadline_past", f.deadline_quote
        )
    elif published and now - published > timedelta(days=180) and not (
        ever and re.search(r"\b(always open|year[- ]round|rolling|ongoing)\b", ever, re.I)
    ):
        availability, reason, quote = "historical", "old_publication_date", f.quote
    elif ever:
        availability, reason, quote = "evergreen", "evergreen_wording", ever
    elif page.has_form and f.application_url and not published:
        availability, reason, quote = "evergreen", "standing_application_form", f.application_quote
    elif opened and (f.application_url or (published and now - published <= timedelta(days=45))):
        availability, reason, quote = "active_campaign", "applications_explicitly_open", opened
    elif re.search(r"\b(?:was|were) (?:looking|seeking|recruiting)\b", " ".join(recruitment_sentences), re.I):
        availability, reason, quote = "historical", "past_recruitment", f.quote
    else:
        availability, reason, quote = "ambiguous", "current_availability_unverified", f.quote
    f.availability, f.availability_quote = availability, quote
    f.reasons.append(reason)


def analyse(page: PageText, final_url: str, now: datetime, *, published: datetime | None = None) -> Finding:
    f = Finding()
    host = urlsplit(final_url).hostname or ""
    f.official = is_official_host(host)
    f.subject_domain = registrable(host) if f.official else None
    sents = sentences(page.text)
    if not sents:
        f.reasons.append("no_text")
        return f
    if EDITORIAL_TITLE.search(page.title or "") and EDITORIAL_PATH.search(urlsplit(final_url).path):
        f.reasons.append("editorial_roundup_or_guide")
        return f
    form_context = page.has_form and CREATOR.search((page.title or "") + " " + page.text[:1800])
    rec: list[str] = []
    for s in sents:
        if s.endswith("?") or CITATION.search(s):
            continue
        if JOBLIKE.search(s) and not re.search(r"\b(creators?|influencers?|ugc|ambassadors?)\b.*\b(apply|join|collab)", s, re.I):
            f.reasons.append("job_posting_like_sentence_ignored")
            continue
        if (CALL.search(s) and CREATOR.search(s)) or (form_context and APPLY_ANCHOR.search(s)):
            rec.append(s)
    job_hits = sum(1 for s in sents if JOBLIKE.search(s))
    if not rec or (job_hits >= 3 and len(rec) < 2):
        f.reasons.append("no_recruitment_language" if not rec else "job_page")
        return f
    f.recruitment = True
    f.quote = max(rec[:10], key=lambda s: (bool(CREATOR.search(s) and CALL.search(s)),
                                            bool(re.match(r"apply\b", s, re.I)), -len(s)))
    f.intent_score = min(len(rec), 5) + (2 if page.has_form else 0) + (1 if APPLY_PATH.search(urlsplit(final_url).path) else 0)

    ctx = rec + [s for s in sents if CREATOR.search(s) or AFFILIATE.search(s)]
    blob = " ".join(ctx[:40])
    agency_hits = len(AGENCY.findall(page.text + " " + (page.title or "")))
    if agency_hits >= 1 and not (AMBASSADOR.search(blob) and agency_hits < 2):
        f.publisher_role = "agency"
        f.signal_type = "agency_recruitment"
        f.collaboration_type = "agency_campaign"
        for s in sents:
            labelled = re.fullmatch(r"(?:Client brand|Campaign brand|Brand partner|Brand): ([A-Z][\w&’' .-]{1,60})", s)
            if labelled and not UNDISCLOSED.search(s):
                f.client_brand_name, f.client_brand_quote = labelled.group(1).rstrip("."), s
                break
        f.brand_undisclosed = f.client_brand_name is None
    elif AMBASSADOR.search(" ".join(rec) + " " + (page.title or "")):
        f.signal_type = "ambassador_program"
        f.collaboration_type = "ambassador_program"
    elif AFFILIATE.search(" ".join(rec) + " " + (page.title or "")):
        f.signal_type = "affiliate_partnership"
        f.collaboration_type = "affiliate_program"
    elif re.search(r"\bUGC\b|user[- ]generated content", blob, re.I):
        f.collaboration_type = "ugc"
    f.subject_name, f.name_source = choose_name(page, host, f.official)

    f.application_url, f.application_quote = _application(page, final_url, f.quote)
    first_person = any(FIRST_PERSON.search(s) for s in rec)
    direct_call = bool(f.application_url or (page.site_name and any(
        re.search(rf"(?<!\w){re.escape(page.site_name)}(?!\w)", s, re.I) for s in rec
    ) and PATH_HINT.search(urlsplit(final_url).path)))
    if f.application_url and f.application_url != final_url and EDITORIAL_PATH.search(urlsplit(final_url).path):
        if not any(supported_deadline(s, published or now) for s in sents):
            f.recruitment = False
            f.reasons.append("editorial_application_reference")
            return f
    f.official = f.official and (first_person or direct_call) and not any(REPORTING.search(s) for s in sents[:8])
    call_indices = {i for i, s in enumerate(sents) if s in rec}
    details = [s for i, s in enumerate(sents) if any(i + j in call_indices for j in (-2, -1, 0, 1, 2))]
    f.compensation_type, f.compensation_basis, f.compensation_quote, creasons = classify_compensation(details)
    f.reasons += creasons
    f.platforms = [k for k, rx in PLATFORMS.items() if any(rx.search(s) for s in details)]
    f.categories = [k for k, rx in NICHE_RE.items() if rx.search((page.title or "") + " " + " ".join(rec))][:4]
    f.countries = [k for k, rx in COUNTRIES.items() if any(rx.search(s) for s in details)][:3]

    best = None
    for s in details:
        if OUR_FOLLOWERS.search(s) and not REQ_CUE.search(OUR_FOLLOWERS.sub("", s)):
            continue
        for m in list(FOLLOWERS.finditer(s)) + list(FOLLOWERS_AFTER.finditer(s)):
            n = parse_count(m.group(1), m.group(2))
            if n and REQ_CUE.search(s) and (best is None or n < best[0]):
                best = (n, s)
    no_minimum = next((s for s in details if NO_FOLLOWER_MINIMUM.search(s)), None)
    if no_minimum:
        f.min_followers, f.followers_quote = 0, no_minimum
    elif best:
        f.min_followers, f.followers_quote = best
    for s in details:
        found = [f"{_WORDNUM.get(m.group(1).lower(), m.group(1))} {m.group(2).lower()}" for m in DELIVERABLE.finditer(s)]
        if found:
            f.deliverables, f.deliverables_quote = list(dict.fromkeys(found))[:5], s
            break

    for s in [*details, *sents]:
        if exp := supported_deadline(s, published or now):
            f.deadline, f.deadline_quote = exp, s
            break
    classify_availability(f, page, rec, now, published)
    for name, val in (("subject_name", f.subject_name), ("min_followers", f.min_followers), ("platforms", f.platforms),
                      ("deliverables", f.deliverables), ("deadline", f.deadline), ("application_url", f.application_url),
                      ("countries", f.countries), ("categories", f.categories)):
        if val is None or val == []:
            f.unknowns.append(name)
    return f
