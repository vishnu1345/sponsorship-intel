"""Article normalization: plain text, conservative URL identity, UTC dates, content hash."""

import hashlib
import html
import re
import time
import unicodedata
import warnings
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from urllib.parse import unquote, urljoin, urlsplit, urlunsplit

from bs4 import BeautifulSoup, MarkupResemblesLocatorWarning

from app.crawler.parse import RawEntry
from app.normalization import URL_MAX_LENGTH, normalize_url

TITLE_MAX = 500
SUMMARY_MAX = 2000
EXTERNAL_ID_MAX = 1024
EARLIEST_VALID_DATE = datetime(1995, 1, 1, tzinfo=UTC)
FUTURE_TOLERANCE = timedelta(days=2)

# Query parameters that only track campaigns/clicks and never identify an article.
TRACKING_PARAMS = frozenset({
    "fbclid", "gclid", "dclid", "gbraid", "wbraid", "msclkid", "yclid", "twclid", "ttclid", "li_fat_id",
    "igshid", "mc_cid", "mc_eid", "_hsenc", "_hsmi", "mkt_tok", "oly_anon_id", "oly_enc_id", "vero_id",
    "_ga", "_gl", "s_cid",
})
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f​‎‏﻿]")
_WHITESPACE = re.compile(r"\s+")
_DROP_TAGS = ("script", "style", "noscript", "template", "iframe", "object", "svg")


def clean_text(value: str | None, max_length: int) -> str | None:
    """HTML -> plain text: strip markup (dropping script/style), decode entities (one extra
    pass for double-escaped feeds), remove control chars, NFC, collapse whitespace, truncate
    at a word boundary with an ellipsis. Returns None when nothing meaningful remains."""
    if value is None:
        return None
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", MarkupResemblesLocatorWarning)
        soup = BeautifulSoup(value, "html.parser")
    for tag in soup.find_all(_DROP_TAGS):
        tag.decompose()
    text = html.unescape(soup.get_text(" "))
    text = unicodedata.normalize("NFC", _CONTROL.sub("", text))
    text = _WHITESPACE.sub(" ", text).strip()
    if not text:
        return None
    if len(text) > max_length:
        cut = text[: max_length - 1]
        space = cut.rfind(" ")
        if space >= int(max_length * 0.8):
            cut = cut[:space]
        text = cut.rstrip(" ,;:-") + "…"
    return text


def _is_tracking(key: str) -> bool:
    k = key.lower()
    return k.startswith("utm_") or k in TRACKING_PARAMS


def strip_tracking_params(query: str) -> str:
    """Remove tracking parameters, keeping every other parameter byte-for-byte and in order."""
    if not query:
        return ""
    kept = [p for p in query.split("&") if p and not _is_tracking(unquote(p.split("=", 1)[0]))]
    return "&".join(kept)


def normalize_article_url(raw_link: str, base_url: str) -> tuple[str, str]:
    """Return (original_absolute_url, normalized_url). Raises ValueError if unusable.

    Relative links are resolved against the feed's final URL. Normalization is conservative:
    scheme/host lowercased, default port and fragment removed, tracking parameters removed;
    path, path case, trailing slash and all other query parameters are preserved.
    """
    absolute = urljoin(base_url, raw_link.strip())
    if len(absolute) > URL_MAX_LENGTH:
        raise ValueError("article URL too long")
    normalized = normalize_url(absolute)  # http(s), public host, no credentials; drops fragment
    parts = urlsplit(normalized)
    normalized = urlunsplit((parts.scheme, parts.netloc, parts.path or "/", strip_tracking_params(parts.query), ""))
    return absolute, normalized


def to_utc(parsed: time.struct_time | None, now: datetime) -> datetime | None:
    """feedparser's *_parsed values are already UTC. Out-of-range dates become None
    (never invented): before 1995 or more than 2 days in the future."""
    if parsed is None:
        return None
    try:
        value = datetime(*parsed[:6], tzinfo=UTC)
    except (TypeError, ValueError, OverflowError):
        return None
    if value < EARLIEST_VALID_DATE or value > now + FUTURE_TOLERANCE:
        return None
    return value


def content_hash(title: str, summary: str | None) -> str:
    """Deterministic SHA-256 of normalized title + summary (for future near-duplicate work;
    intentionally NOT unique: unrelated articles may share titles)."""
    return hashlib.sha256(f"{title}\x1f{summary or ''}".encode()).hexdigest()


@dataclass(frozen=True)
class ArticleCandidate:
    title: str
    summary: str | None
    url: str
    normalized_url: str
    external_id: str | None
    published_at: datetime | None
    content_hash: str


@dataclass(frozen=True)
class InvalidEntry:
    reason: str


def normalize_entry(entry: RawEntry, base_url: str, now: datetime) -> ArticleCandidate | InvalidEntry:
    title = clean_text(entry.title, TITLE_MAX)
    if not title:
        return InvalidEntry("missing title")
    if not entry.link:
        return InvalidEntry("missing link")
    try:
        url, normalized = normalize_article_url(entry.link, base_url)
    except ValueError as exc:
        return InvalidEntry(f"unusable link: {exc}")
    summary = clean_text(entry.summary, SUMMARY_MAX)
    external_id = None
    if entry.entry_id:
        external_id = _WHITESPACE.sub(" ", _CONTROL.sub("", entry.entry_id)).strip()[:EXTERNAL_ID_MAX] or None
    return ArticleCandidate(
        title=title,
        summary=summary,
        url=url,
        normalized_url=normalized,
        external_id=external_id,
        published_at=to_utc(entry.published_parsed, now),
        content_hash=content_hash(title, summary),
    )
