"""Recognize an explicitly named brand, collaboration verb and one public platform handle in one sentence."""
import re
from dataclasses import dataclass

from app.agents.untrusted import looks_like_injection
from app.recruitment.extract import parse_count
from app.taxonomy import CATEGORY_IDS

TOPICS = {"skincare": "beauty", "haircare": "beauty", "makeup": "beauty", "streetwear": "fashion",
          "mobile gaming": "gaming", "consumer electronics": "technology", "home fitness": "fitness",
          "nutrition": "fitness", "personal finance": "finance"}
ROOTS = {"beauty": "beauty-personal-care", "fitness": "fitness-wellness", "food": "food-beverage"}
_CATEGORIES = "|".join(sorted((CATEGORY_IDS - {"other"}) | TOPICS.keys()))
_PLATFORMS = "Instagram|TikTok|LinkedIn|Facebook"
_BRAND = r"(?P<brand>[A-Z][\w&'-]*(?: (?:[A-Z][\w&'-]*|&)){0,5})"
_CREATOR = (rf"(?:(?P<country>India|UK|US)-based )?(?:(?P<category>{_CATEGORIES}) )?"
            rf"(?:(?P<platform>{_PLATFORMS}) )?(?:(?:content )?creator |influencer )?"
            r"@(?P<handle>[a-zA-Z0-9_][a-zA-Z0-9_.-]{0,58}[a-zA-Z0-9_-]|[a-zA-Z0-9_])"
            rf"(?: on (?P<on>{_PLATFORMS}))?"
            r"(?: \((?P<size>[\d,]+(?:\.\d+)?)\s*(?P<unit>k|m|lakh|million)? followers\))?")
_VERBS = {"partnered with": ("other_collaboration", "creator_led_advertising", "unknown"),
          "collaborated with": ("other_collaboration", "creator_led_advertising", "unknown"),
          "sponsored": ("sponsorship", "disclosed_sponsorship", "unknown"),
          "paid": ("sponsorship", "disclosed_sponsorship", "paid"),
          "gifted products to": ("gifted", "gifted_collaboration", "gifted"),
          "appointed": ("ambassador", "ambassador_program", "unknown"),
          "signed a commission agreement with": ("affiliate", "affiliate_partnership", "affiliate_commission"),
          "signed an affiliate partnership with": ("affiliate", "affiliate_partnership", "unknown")}
_FORWARD = re.compile(_BRAND + r" (?:has )?(?P<verb>" + "|".join(_VERBS) + ") " + _CREATOR)
_BACK = re.compile(_CREATOR + r" (?P<verb>partnered with|collaborated with|was sponsored by|received gifts from) " + _BRAND)
_CAMPAIGN = re.compile(r' for (?:the |its )?["“]([^"”\n]{2,80})["”] campaign', re.I)
_NAMED_AMBASSADOR = re.compile(_BRAND + r" (?:has )?(?:named|appointed|signed) "
    r"(?:(?:actor|actress|creator|influencer|athlete) )?[A-Z][\w’-]+(?: [A-Z][\w’-]+){1,3} "
    r"as (?:its |the |their |a )?(?:new )?brand ambassador(?: for [^.!?]{2,120})?[.!]?")
_UNSAFE = re.compile(r"\b(?:not|never|denies?|rumou?r|alleged|if|might|would|could|hypothetical|reportedly|"
                     r"youtube|transcript|repost|screenshots?|according to|example)\b|youtu\.be", re.I)


@dataclass(frozen=True)
class Claim:
    brand: str
    platform: str | None
    handle: str | None
    category: str | None
    niche_slug: str | None
    country: str | None
    audience: int | None
    campaign: str | None
    relationship: str
    signal_type: str
    compensation: str
    quote: str


def claims(content: str, *, portfolio_host: str | None = None) -> list[Claim]:
    if looks_like_injection(content) or re.search(r"youtube|youtu\.be|transcript", content, re.I):
        return []
    found = []
    for line in re.split(r"\n+|(?<=[.!?])\s+", content[:20000]):
        line = line.strip()
        if len(line) > 600 or _UNSAFE.search(line):
            continue
        appointment = _NAMED_AMBASSADOR.fullmatch(line)
        if appointment:
            found.append(Claim(appointment["brand"], None, None, None, None, None, None, None,
                               "ambassador", "ambassador_program", "unknown", line))
            continue
        # Only an explicitly granted individual portfolio may speak for its own site identity.
        if portfolio_host and len(portfolio_host) <= 60:
            portfolio = re.fullmatch(r"(?:As an? (?P<topic>" + _CATEGORIES + r") creator, )?I "
                                     r"(?P<verb>partnered with|collaborated with|was sponsored by) " + _BRAND +
                                     r"(?: for (?:the )?[“\"](?P<campaign>[^”\"]{2,80})[”\"] campaign)?[.!]?", line)
            if portfolio:
                topic = portfolio["topic"]
                relation, signal, compensation = _VERBS["sponsored" if portfolio["verb"] == "was sponsored by"
                                                       else portfolio["verb"]]
                found.append(Claim(portfolio["brand"], "website", portfolio_host, TOPICS.get(topic, topic),
                                   ROOTS.get(topic, (topic or "").replace(" ", "-")) or None, None, None,
                                   (portfolio["campaign"] or "").casefold() or None, relation, signal, compensation, line))
                continue
        if line.count("@") != 1:
            continue
        match = _FORWARD.match(line) or _BACK.match(line)
        if not match:
            continue
        g = match.groupdict()
        platform = g["platform"] or g["on"]
        if not platform or (g["platform"] and g["on"] and g["platform"] != g["on"]):
            continue
        verb = {"was sponsored by": "sponsored", "received gifts from": "gifted products to"}.get(g["verb"], g["verb"])
        tail = line[match.end():].rstrip(".! ")
        if verb == "appointed":
            m = re.match(r" as (?:its |a |their )?brand ambassador\b", tail)
            if not m:
                continue
            tail = tail[m.end():]
        campaign = _CAMPAIGN.fullmatch(tail)
        if tail and not campaign:
            continue
        if verb == "paid" and not campaign:  # payment alone could be unrelated to a promotion
            continue
        relation, signal, compensation = _VERBS[verb]
        found.append(Claim(g["brand"], platform.lower(), g["handle"].lower(), TOPICS.get(g["category"], g["category"]),
                           ROOTS.get(g["category"], (g["category"] or "").replace(" ", "-")) or None,
                           {"India": "IN", "US": "US", "UK": "GB"}.get(g["country"]),
                           parse_count(g["size"], g["unit"]) if g["size"] else None,
                           campaign[1].casefold() if campaign else None, relation, signal, compensation, line))
    return found[:20]
