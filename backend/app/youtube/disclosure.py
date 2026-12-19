"""Identify source-attributed disclosures. Descriptions are untrusted plain text."""

import re
from dataclasses import dataclass

from app.evidence.text import clean_observed_text

NAME = r"(?P<brand>[\w&][\w&'.’ -]{1,48}?)"
END = r"(?=\s*(?:[.!?,;:|\n]|$|https?://| for (?:this|the) video\b))"
RULES = (
    ("disclosed_sponsorship", "unknown", rf"(?:this video (?:is )?sponsored by|paid partnership with|sponsor:)\s*{NAME}{END}"),
    ("gifted_collaboration", "gifted", rf"(?:gifted (?:to me )?by|products? (?:were |was )?provided free by)\s*{NAME}{END}"),
    ("affiliate_partnership", "affiliate_commission", rf"(?:affiliate (?:partner|program)\s*[:–-]|i earn (?:a )?commission from)\s*{NAME}{END}"),
)
PATTERNS = [(kind, compensation, re.compile(pattern, re.I)) for kind, compensation, pattern in RULES]
AMBIGUOUS = re.compile(r"(?i)#ad\b|#sponsored\b|in (?:collaboration|partnership) with|partnered with|affiliate links?|gifted|paid promotion")
CODE = re.compile(r"(?i)\b(?:discount|promo|coupon) code\b|\buse (?:my )?code\b")
NEGATED = re.compile(r"(?i)\b(?:not sponsored|not (?:an? )?affiliate|unpaid|unsponsored|not a paid|never sponsored|no affiliation)\b")
INSTRUCTION = re.compile(r"(?i)ignore (?:previous|prior|all)|(?:system|assistant|developer)\s*:|(?:say|report|output|classify) .{0,50}sponsor")
CLEAN_NAME = re.compile(r"(?i)\b(?:and|or|with|today|links?|this|unknown|undisclosed)\b")
SPLIT_SPONSOR = re.compile(rf"(?i)\bthis video is sponsored\.\s*(?:the|our) sponsor is\s+{NAME}{END}")


@dataclass(frozen=True)
class Claim:
    brand: str
    kind: str
    compensation: str
    quote: str


def clean_lines(text):
    return [line.strip() for line in clean_observed_text(text).splitlines()
            if line.strip() and not INSTRUCTION.search(line) and not NEGATED.search(line)]


def claims(text):
    out = {}
    for line in clean_lines(text):
        for kind, compensation, pattern in PATTERNS:
            for match in pattern.finditer(line):
                brand = match["brand"].strip()
                if not CLEAN_NAME.search(brand):
                    out.setdefault((brand.casefold(), kind), Claim(brand, kind, compensation, match[0].strip()))
    return list(out.values())[:15]


def labels(text, official):
    return {"paid_promotion_declared": official, "promotional_code": bool(CODE.search(text)),
            "ambiguous_disclosure": bool(official or AMBIGUOUS.search(text) or SPLIT_SPONSOR.search(text))}


def validate_fallback(text, quote):
    # The model may locate a two-sentence disclosure. It cannot establish an identity from a generic tag.
    if isinstance(quote, str) and len(quote) <= 240 and quote in "\n".join(clean_lines(text)):
        match = SPLIT_SPONSOR.fullmatch(quote.rstrip("."))
        if match and not CLEAN_NAME.search(match["brand"]):
            return Claim(match["brand"].strip(), "disclosed_sponsorship", "unknown", quote)
    return None
