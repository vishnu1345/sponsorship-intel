"""Feed parsing. feedparser only ever receives bytes wrapped in BytesIO, so it never opens
URLs or files. External entities are not resolved (feedparser disables external general
entities; documents declaring entities are rejected up front)."""

import io
import re
import time
from dataclasses import dataclass

import feedparser


class FeedParseError(Exception):
    pass


_ENTITY_DECLARATION = re.compile(rb"<!ENTITY", re.IGNORECASE)


@dataclass(frozen=True)
class RawEntry:
    title: str | None
    summary: str | None
    link: str | None
    entry_id: str | None
    published_parsed: time.struct_time | None
    published_raw: str | None


@dataclass(frozen=True)
class ParsedFeed:
    entries: list[RawEntry]
    total_entries: int
    feed_format: str
    bozo: bool


def _text(value: object) -> str | None:
    return value if isinstance(value, str) else None


def _link(entry: dict) -> str | None:
    link = _text(entry.get("link"))
    if link:
        return link
    for item in entry.get("links") or []:
        if isinstance(item, dict) and item.get("rel", "alternate") == "alternate" and _text(item.get("href")):
            return item["href"]
    return None


def parse_feed(content: bytes, base_url: str, max_entries: int, content_type: str | None = None) -> ParsedFeed:
    if not content or not content.strip():
        raise FeedParseError("empty response body")
    if _ENTITY_DECLARATION.search(content):
        raise FeedParseError("XML entity declarations are not accepted")
    headers = {"content-location": base_url}
    if content_type:
        headers["content-type"] = content_type  # lets feedparser pick the declared charset
    result = feedparser.parse(
        io.BytesIO(content),
        response_headers=headers,
        resolve_relative_uris=True,
        sanitize_html=True,
    )
    version = result.get("version") or ""
    entries = result.get("entries") or []
    if not version and not entries:
        raise FeedParseError("response is not a recognizable RSS or Atom feed")
    raw = [
        RawEntry(
            title=_text(e.get("title")),
            summary=_text(e.get("summary")),
            link=_link(e),
            entry_id=_text(e.get("id")),
            published_parsed=e.get("published_parsed"),
            published_raw=_text(e.get("published")),
        )
        for e in entries[:max_entries]
    ]
    return ParsedFeed(entries=raw, total_entries=len(entries), feed_format=version or "unknown",
                      bozo=bool(result.get("bozo")))
