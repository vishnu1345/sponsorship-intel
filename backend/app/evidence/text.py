"""Text helpers for evidence: personal-data scrubbing, fingerprints, near-duplicate hashing. Pure functions."""

from __future__ import annotations

import hashlib
import re
import unicodedata

MAX_OBSERVED_TEXT = 20_000
_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
_PHONE = re.compile(r"(?<![\w/])\+?\d[\d\s().-]{8,}\d(?![\w/])")
_WS = re.compile(r"\s+")
_WORD = re.compile(r"[^\W_]+", re.UNICODE)


def scrub_personal_data(value: str | None) -> str:
    """Remove email addresses and phone numbers: evidence needs the public claim, not contact details (business
    contacts only enter through app.contacts, with provenance)."""
    if not value:
        return ""
    return _PHONE.sub("[phone]", _EMAIL.sub("[email]", value))


def clean_observed_text(value: str | None, limit: int = MAX_OBSERVED_TEXT) -> str:
    text = unicodedata.normalize("NFKC", scrub_personal_data(value))
    text = "".join(ch for ch in text if ch == "\n" or ch >= " ").strip()
    return text[:limit]


def comparison_text(value: str) -> str:
    """Casefolded words only: the form fingerprints are computed on, so whitespace/punctuation/case never matter."""
    return " ".join(_WORD.findall(unicodedata.normalize("NFKC", value).casefold()))


def content_fingerprint(*parts: str | None) -> str:
    return hashlib.sha256(comparison_text(" ".join(p for p in parts if p)).encode()).hexdigest()


def simhash64(value: str) -> int:
    """64-bit simhash over word 3-shingles, returned as a SIGNED integer (BIGINT). Heuristic near-duplicate hash:
    syndicated copies with small edits land within a few bits of each other."""
    words = comparison_text(value).split()
    shingles = [" ".join(words[i:i + 3]) for i in range(max(1, len(words) - 2))] if words else [""]
    counts = [0] * 64
    for sh in shingles:
        h = int.from_bytes(hashlib.blake2b(sh.encode(), digest_size=8).digest(), "big")
        for bit in range(64):
            counts[bit] += 1 if (h >> bit) & 1 else -1
    out = sum(1 << bit for bit in range(64) if counts[bit] > 0)
    return out - (1 << 64) if out >= (1 << 63) else out


def hamming(a: int, b: int) -> int:
    return bin((a ^ b) & ((1 << 64) - 1)).count("1")


def quote_in_text(quote: str | None, text: str) -> bool:
    """A quote is valid only if it occurs verbatim (whitespace-insensitive) in the observed text."""
    if not quote or not quote.strip():
        return False
    return _WS.sub(" ", quote.strip()) in _WS.sub(" ", text)
