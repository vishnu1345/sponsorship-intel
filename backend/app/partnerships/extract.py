"""Conservative public program and agency case extraction. All fields carry source text."""
import re
from urllib.parse import urlsplit

from app.agents.untrusted import looks_like_injection
from app.evidence.text import clean_observed_text, comparison_text, quote_in_text
from app.recruitment import extract as X
from app.recruitment.pagetext import https_url
from app.reverse.extract import claims
from app.recruitment.adapter import Rejected

_PROGRAM = re.compile(r"\b(?:affiliate|ambassador|creator|influencer|referral)\s+(?:program(?:me)?|application|partnership|community|network|collaboration|opportunities)|\b(?:creator|influencer)\s+(?:application|collaborat\w+|partnership)|\bjoin (?:our|the) (?:creators?|affiliates?|ambassadors?)\b", re.I)
_CALL = re.compile(r"\b(?:apply|applications?|join|sign ?up|register|become|looking for|inviting|invites|welcome|enroll|fill (?:out|in))\b", re.I)
_COMMISSION = re.compile(r"\bcommission\b|\b(?:earn|receive)\s+(?:up to\s+)?\d+(?:\.\d+)?\s*%.*\b(?:sales?|orders?|purchases?|revenue)\b", re.I)
_REFERRAL = re.compile(r"\b(?:referral (?:reward|bonus)|(?:earn|receive|get)\s+(?:up to\s+)?(?:₹|Rs\.?|INR|\$)\s*\d[\d,.]*\s*(?:for|per|on)\s+(?:each |every |a )?(?:successful |qualified |confirmed )?(?:referral|signup|sign-up|lead))\b", re.I)
_FIXED = re.compile(r"\b(?:fixed (?:fee|payment|rate|remuneration)|flat (?:fee|payment|rate)|guaranteed fee)\b|(?:₹|Rs\.?|INR|\$)\s*\d[\d,.]*\s*(?:per|for each|for every)\s+(?:reel|post|video|campaign|deliverable|story)\b", re.I)
_BARTER = re.compile(r"\b(?:barter|product[- ]for[- ]content|(?:product|box|gift|sample)s?\b.{0,80}\b(?:in exchange for|in return for)\b)\b", re.I)
_GIFT = re.compile(r"\b(?:gifted|gifting|complimentary (?:products?|samples?|box)|free (?:products?|samples?|PR products?)|PR (?:products?|packages?|box))\b", re.I)
_PAID = re.compile(r"\bpaid (?:campaigns?|collaborations?|UGC|sponsorships?|partnerships?)\b", re.I)
_NEGATED = re.compile(r"\b(?:no|not|never|without|does not|do not)\b", re.I)
_HEDGE = re.compile(r"\b(?:may|might|could|possible|potential|optional|discretion|may also|unlock|opportunities|considered|high performers|top performers)\b", re.I)
_CASE = re.compile(r"\b(?:case stud(?:y|ies)|campaign results|strategy and execution|client brief|our work|campaign showcase)\b", re.I)
_EXECUTED = re.compile(r"\b(?:partnered|collaborated|worked with|onboarded|participated|launched|executed|delivered|created|ran|approached us|sought our|we chose|we took|we leveraged|we reached out|were a part of)\b", re.I)
_CASE_CONTEXT = re.compile(r"\b(?:campaign|influencers?|creators?|ambassadors?|collaborat\w+)\b", re.I)
_LABEL_BRAND = re.compile(r"^(?:client(?: brand)?|brand|advertiser|campaign brand)\s*:\s*([\w][\w '&.\-]{1,70})\s*$", re.I)
_CASE_TITLE = re.compile(r"^(?:Client Case Study:\s*Influencer Marketing for\s+|Case Study:\s*|How\s+)?([A-Z][\w&.'-]*(?: [A-Z][\w&.'-]*){0,3})(?:['’]s)?\s*(?:[:–—-]\s*|\s+)(?:Successful\s+|Influencer Marketing|Influencer Campaign|Marketing Campaign|Creator Ecosystem|Generated|Built|Scaled|Campaign Case Study|Case Study)", re.I)
_CASE_FOR = re.compile(r"^(?:Client Case Study:\s*)?Influencer Marketing(?: Campaign)? for ([A-Z][\w &.'-]{1,70}?)(?:\s*[-–—|:]\s*Case(?: Study)?|$)", re.I)
_CLIENT_SENTENCE = re.compile(r"^([A-Z][\w&.'-]*(?: [A-Z&][\w&.'-]*){0,4}) (?:approached us|reached out to us)\b")
_NAME_LIST = re.compile(r"^([A-Z][a-z]+(?: [A-Z][a-z]+){1,3}(?:, [A-Z][a-z]+(?: [A-Z][a-z]+){1,3}){1,5})(?: and many more)? were (?:some of )?the .*?influencers who were a part of (?:this|the) campaign")
_NAME = re.compile(r"\b([A-Z][a-z]+(?: [A-Z][a-z]+){1,3})\s*\((?:the )?(?:brand )?ambassador\)|\b(?:actor|actress|creator|influencer|athlete)\s+([A-Z][a-z]+(?: [A-Z][a-z]+){1,3})\s+(?:became|was named|was appointed|partnered)")
_RATES = re.compile(r"\b\d{1,3}(?:\.\d{1,2})?\s*%")
_MONEY = re.compile(r"(?:₹|Rs\.?|INR|USD|\$)\s*\d[\d,]*(?:\.\d+)?", re.I)



def tidy(value, limit=500):
    return " ".join(clean_observed_text(value, limit).split()) if value else ""


def compensation(lines):
    """Store quoted terms separately; a rate is a reported condition, not a per-post payment."""
    terms = []
    for line in lines:
        if (line.endswith("?") or looks_like_injection(line) or re.search(r"federal trade commission|if you make a purchase through this link|some of the services we recommend|commission calculator|^referrals? & commission$", line, re.I) or re.search(r"\b(?:you pay|pay (?:us|a fee)|registration fee|application fee|membership fee)\b", line, re.I)):
            continue
        # Split independent sentences upstream; a negated payment or commission clause may still describe a different reward.
        if _NEGATED.search(line) and not re.search(r"\b(?:no guaranteed payment|no fixed fee)\b", line, re.I):
            continue
        kinds = []
        if _COMMISSION.search(line) and not re.fullmatch(r"commission", line, re.I):
            kinds.append("affiliate_commission")
        if _REFERRAL.search(line) and not _COMMISSION.search(line):
            kinds.append("referral_reward")
        if _BARTER.search(line):
            kinds.append("barter")
        elif _GIFT.search(line) and not re.search(r"\b(?:customers?|followers|referrals) (?:get|receive)\b", line, re.I):
            kinds.append("gifted")
        if _FIXED.search(line) and not _NEGATED.search(line):
            kinds.append("fixed_fee")
        elif _PAID.search(line) and not _COMMISSION.search(line) and not _NEGATED.search(line):
            kinds.append("paid_unspecified")
        for kind in kinds:
            quote = tidy(line)
            if quote:
                terms.append({"kind": kind, "quote": quote, "conditional": bool(_HEDGE.search(line)),
                              "rates": _RATES.findall(line)[:6] if kind == "affiliate_commission" else [],
                              "amounts": _MONEY.findall(line)[:5]})
    # An uncertain offer of additional gifting or paid work is not a guaranteed mixed compensation package.
    definite = {t["kind"] for t in terms if not t["conditional"] or (t["kind"] in ("affiliate_commission", "referral_reward") and (t["rates"] or t["amounts"]))}
    if "fixed_fee" in definite:
        definite.discard("paid_unspecified")
    if "barter" in definite:
        definite.discard("gifted")
    model = "hybrid" if len(definite) > 1 else next(iter(definite), "unspecified")
    return model, list({(t["kind"], t["quote"]): t for t in terms}.values())[:18]


def safe_application(value):
    url = https_url(value) if value else None
    if url and not urlsplit(url).query and not re.search(r"/(?:login|signin|account|checkout|cart|api)(?:/|$)", urlsplit(url).path, re.I):
        return url
    return None


def explicit_brand(lines, title, grant):
    if grant.kind == "brand":
        name = comparison_text(grant.name)
        quote = next((l for l in [title, *lines[:30]] if name and re.search(rf"\b{re.escape(name)}\b", comparison_text(l))), None)
        return (grant.name, quote) if quote else (None, None)
    for line in lines[:50]:
        m = _LABEL_BRAND.fullmatch(line)
        if m and not X.UNDISCLOSED.search(m[1]) and comparison_text(m[1]) != comparison_text(grant.name):
            return m[1].strip(), line
    if grant.kind == "agency":
        for line in [*lines[:50], title]:
            match = _CLIENT_SENTENCE.match(line) or _CASE_FOR.fullmatch(line)
            if match and comparison_text(match[1]) not in ("they", "we", "our client", "the client", comparison_text(grant.name)) and not X.UNDISCLOSED.search(match[1]):
                return match[1].strip(), line
    if grant.kind == "network":
        found = re.match(r"^([A-Z][\w&.'-]*(?: [A-Z][\w&.'-]*){0,4})\s+(?:Affiliate|Ambassador)\s+Program", title)
    else:
        found = _CASE_TITLE.match(title)
    if found and comparison_text(found[1]) != comparison_text(grant.name) and not X.UNDISCLOSED.search(found[1]):
        name = found[1].strip(" '’:-")
        if name.casefold() not in ("client", "brand", "creator", "affiliate", "influencer", "our", "how", "case study"):
            return name, title
    return None, None


def program_finding(page, url, grant, now, published, lines, title):
    finding = X.analyse(page, url, now, published=published)
    hints = [l for l in [title, *lines[:45]] if _PROGRAM.search(l)]
    calls = [l for l in lines if _CALL.search(l) and (X.CREATOR.search(l) or _PROGRAM.search(l)) and not l.endswith("?")]
    if not hints or (not calls and not (finding.recruitment and finding.official)):
        return None
    if X.EDITORIAL_TITLE.search(title) or X.EDITORIAL_PATH.search(urlsplit(url).path) or X.JOBLIKE.search(title):
        return None
    quote = tidy(finding.quote if finding.recruitment and finding.official else calls[0])
    if not quote or X.REPORTING.search(quote) or X.UNDISCLOSED.search(quote) and grant.kind == "brand":
        return None
    brand, brand_quote = explicit_brand(lines, title, grant)
    if grant.kind == "brand" and not brand:
        return None
    if grant.kind == "network" and not brand:
        return None  # generic network advertising is not a merchant listing
    program_text = " ".join([title, *hints[:5]])
    ptype = "ambassador" if re.search(r"\bambassador\b", program_text, re.I) else "affiliate" if re.search(r"\baffiliate\b", program_text, re.I) else "referral" if re.search(r"\breferral\b", program_text, re.I) else "creator"
    signal = "agency_recruitment" if grant.kind != "brand" and not brand else {"ambassador": "ambassador_program", "affiliate": "affiliate_partnership", "referral": "affiliate_partnership", "creator": "agency_recruitment" if grant.kind == "agency" else "direct_creator_recruitment"}[ptype]
    model, terms = compensation(lines)
    application = safe_application(finding.application_url)
    app_quote = tidy(finding.application_quote)
    if application is None:
        for label, href in page.links:
            label = tidy(label)
            if _CALL.search(label) and not re.search(r"newsletter|shop|whatsapp|contact|login|learn more", label, re.I) and ((urlsplit(href).hostname or "").removeprefix("www.") in ((urlsplit(url).hostname or "").removeprefix("www."), X.registrable(urlsplit(url).hostname or "")) or (urlsplit(href).hostname or "").removeprefix("www.") in ("forms.gle", "docs.google.com", "typeform.com", "jotform.com")):
                application = safe_application(href)
                if application:
                    app_quote = label
                    break
    if not application and page.has_form:
        application, app_quote = safe_application(url), quote
    if not application:
        # A literal on-page self application URL is evidence even if it is not a hyperlink.
        for line in lines:
            if _CALL.search(line) and urlsplit(url).hostname.removeprefix("www.") + urlsplit(url).path.rstrip("/") in line:
                application, app_quote = safe_application(url), line
                break
    if application and not quote_in_text(app_quote, page.text):
        application, app_quote = None, None
    deadline, deadline_quote = finding.deadline, tidy(finding.deadline_quote)
    if not deadline:
        for line in lines:
            if _CALL.search(line) and (parsed := X.supported_deadline(line, published or now)):
                deadline, deadline_quote = parsed, line
                break
    # Reuse MS2 lifecycle rules with verified application evidence and explicit deadlines.
    finding.deadline, finding.deadline_quote, finding.application_url = deadline, deadline_quote, application
    finding.application_quote = app_quote
    finding.quote = quote
    X.classify_availability(finding, page, calls or [quote], now, published)
    if finding.availability == "ambiguous" and application and not published and _PROGRAM.search(program_text) and not re.search(r"\b(?:deadline|until|last date|season|limited time|campaign)\b", " ".join([title, *calls]), re.I):
        finding.availability, finding.availability_quote = "evergreen", app_quote or quote
    req = {}
    req_quotes = []
    for field, rxmap in (("platforms", X.PLATFORMS), ("countries", X.COUNTRIES), ("categories", X.NICHE_RE)):
        local = [(k, l) for l in lines if (_PROGRAM.search(l) or re.search(
            r"\b(?:creators?|influencers?|affiliates?|ambassadors?|audience|followers?|content|niche|eligible|applicants?|social media)\b", l, re.I))
            and not re.search(r"example|such as our|our (?:software|apps|products)|global presence", l, re.I)
            for k, rx in rxmap.items() if rx.search(l)]
        if local:
            req[field] = list(dict.fromkeys(k for k, _ in local))[:6]
            req_quotes.extend(l for _, l in local[:6])
    if finding.min_followers is not None and finding.followers_quote:
        req["min_followers"] = finding.min_followers
        req_quotes.append(tidy(finding.followers_quote))
    if finding.deliverables and finding.deliverables_quote:
        req["deliverables"] = finding.deliverables
        req_quotes.append(tidy(finding.deliverables_quote))
    if application and app_quote:
        req["application_url"] = application
        req_quotes.append(app_quote)
    # Program title, source-specific quotes, and actual application identity allow conservative matching.
    return {"kind": "program", "program_type": ptype, "signal_type": signal, "brand": brand, "brand_quote": brand_quote,
            "title": title, "quote": quote, "availability": finding.availability, "availability_quote": tidy(finding.availability_quote),
            "deadline": deadline.isoformat() if deadline else None, "deadline_quote": deadline_quote, "application_url": application,
            "application_quote": app_quote, "model": model, "terms": terms, "requirements": req,
            "requirement_quotes": list(dict.fromkeys(q for q in req_quotes if q))[:12], "creator": None, "named_creators": []}


def case_findings(page, grant, lines, title):
    if grant.kind != "agency" or not _CASE.search(title + " " + " ".join(lines[:50])):
        return []
    # Require a real past collaboration assertion in authored text. Never turn an embed, roster or client logo into an edge.
    support = next((l for l in lines if _CASE_CONTEXT.search(l) and _EXECUTED.search(l) and not _NEGATED.search(l) and not l.endswith("?")), None)
    if not support:
        return []
    brand, brand_quote = explicit_brand(lines, title, grant)
    rows = []
    if not re.search(r"youtube (?:api|transcript)|youtu\.be|instagram embed|screenshots?", " ".join(lines[:80]), re.I):
        for claim in claims("\n".join(lines)):
            if comparison_text(claim.brand) == comparison_text(grant.name):
                continue
            if brand and comparison_text(claim.brand) != comparison_text(brand):
                continue
            if not claim.handle or not claim.platform:
                continue
            rows.append({"kind": "case", "program_type": "historical_campaign", "signal_type": claim.signal_type,
                         "brand": claim.brand, "brand_quote": claim.quote, "title": title, "quote": claim.quote,
                         "availability": "historical", "availability_quote": claim.quote, "deadline": None, "deadline_quote": None,
                         "application_url": None, "application_quote": None, "model": {"paid":"paid_unspecified", "affiliate_commission":"affiliate_commission", "gifted":"gifted"}.get(claim.compensation, "unspecified"),
                         "terms": [], "requirements": {}, "requirement_quotes": [],
                         "creator": {"platform":claim.platform, "handle":claim.handle, "relationship":claim.relationship}, "named_creators": []})
    if rows:
        return rows[:10]
    names = []
    for l in lines:
        if _CASE_CONTEXT.search(l) and not _NEGATED.search(l):
            for match in _NAME.finditer(l):
                names.append({"name": match[1] or match[2], "quote": l})
            if match := _NAME_LIST.match(l):
                names.extend({"name": name, "quote": l} for name in match[1].split(", "))
    return [{"kind": "case", "program_type": "historical_campaign", "signal_type": "creator_led_advertising" if brand else "agency_recruitment", "brand": brand,
        "brand_quote": brand_quote, "title": title, "quote": support, "availability": "historical", "availability_quote": support,
        "deadline": None, "deadline_quote": None, "application_url": None, "application_quote": None, "model": "unspecified",
        "terms": [], "requirements": {}, "requirement_quotes": [], "creator": None, "named_creators": names[:8]}]



def agency_cards(lines, grant):
    """A narrow card parser for explicitly labelled, self-contained public agency listings.

    Undated 'live' listings are ambiguous even when a page shows an Apply button.
    No values from a neighbouring card or embedded application form are borrowed.
    """
    marker = re.compile(r"^why choose ([A-Z][A-Z0-9 &.'-]{1,70})\?\s*$", re.I)
    starts = [(i, marker.fullmatch(line)) for i, line in enumerate(lines) if marker.fullmatch(line)]
    if len(starts) < 2:
        return []
    found = []
    for pos, (i, match) in enumerate(starts[:15]):
        block = lines[i+1:starts[pos+1][0] if pos+1 < len(starts) else min(i+25, len(lines))]
        apply = next((j for j, line in enumerate(block) if re.fullmatch(r"apply(?: now| here)?[.!]?", line, re.I)), None)
        if apply is None or apply < 1:
            continue
        card = block[:apply+1]
        brand = match[1].strip()
        if comparison_text(brand) == comparison_text(grant.name) or X.UNDISCLOSED.search(brand):
            continue
        title = card[0]
        description = next((l for l in card[1:] if len(l) >= 25), None)
        if not description:
            continue
        model, terms = compensation(card)
        requirements = {}
        req_quotes = []
        fields = card[card.index(description)+1:-1]
        for field, rxmap in (("platforms", X.PLATFORMS), ("categories", X.NICHE_RE), ("countries", X.COUNTRIES)):
            values = [(k, line) for line in fields for k, rx in rxmap.items() if rx.search(line)]
            if values:
                requirements[field] = list(dict.fromkeys(k for k, _ in values))[:6]
                req_quotes.extend(line for _, line in values[:6])
        past = bool(re.search(r"\b(?:campaign was|campaign ran|was launched|was rolled out|had been)\b", description, re.I))
        found.append({"kind":"program", "program_type":"creator", "signal_type":"agency_recruitment", "brand":brand,
            "brand_quote":lines[i], "title":title, "quote":description, "availability":"historical" if past else "ambiguous",
            "availability_quote": description if past else card[-1], "deadline":None, "deadline_quote":None, "application_url":None,
            "application_quote":card[-1], "model":model, "terms":terms, "requirements":requirements,
            "requirement_quotes":list(dict.fromkeys(req_quotes))[:12], "creator":None, "named_creators":[]})
    return found


def extract(page, url, grant, now, published=None):
    text = clean_observed_text(page.text)
    if looks_like_injection(text) or looks_like_injection(page.title or ""):
        raise Rejected("untrusted_instruction")
    title = tidy(page.title) or ""
    lines = [tidy(l) for l in X.sentences(text) if not re.search(r"view this post on instagram|a post shared by|youtube transcript|\b(sample|example)\b", l, re.I)]
    lines = [l for l in lines if l]
    if grant.kind == "agency":
        cards = agency_cards([tidy(line) for line in text.splitlines() if tidy(line)], grant)
        if cards:
            return cards
        cases = case_findings(page, grant, lines, title)
        if cases:
            return cases
    program = program_finding(page, url, grant, now, published, lines, title)
    return [program] if program else []
