"""Webpage text extraction for fetch_webpage. HTML is parsed, never rendered or executed."""

from __future__ import annotations

import re
import warnings
from dataclasses import dataclass
from datetime import UTC, datetime

from bs4 import BeautifulSoup, MarkupResemblesLocatorWarning

from app.agents.untrusted import clean

HTML_TYPES = ("text/html", "application/xhtml+xml")
_DROP = ("script", "style", "noscript", "template", "iframe", "object", "svg", "nav", "footer", "header",
         "aside", "form", "button", "select", "input")
_CHARSET = re.compile(r"charset=([\w.-]+)", re.IGNORECASE)
_DATE_META = (("property", "article:published_time"), ("name", "article:published_time"),
              ("itemprop", "datePublished"), ("name", "date"), ("name", "pubdate"), ("name", "publish-date"),
              ("property", "og:published_time"))
MAX_PAGE_TEXT = 20_000


@dataclass(frozen=True)
class ExtractedPage:
    title: str
    description: str
    published_at: datetime | None
    text: str


def _parse_date(raw: str | None, now: datetime) -> datetime | None:
    if not raw:
        return None
    try:
        value = datetime.fromisoformat(raw.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    value = value if value.tzinfo else value.replace(tzinfo=UTC)
    value = value.astimezone(UTC)
    if value.year < 1995 or (value - now).days > 2:
        return None
    return value


def decode(body: bytes, content_type: str | None) -> str:
    match = _CHARSET.search(content_type or "")
    encoding = match.group(1) if match else "utf-8"
    try:
        return body.decode(encoding, errors="replace")
    except LookupError:
        return body.decode("utf-8", errors="replace")


def extract(html_text: str, now: datetime) -> ExtractedPage:
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", MarkupResemblesLocatorWarning)
        soup = BeautifulSoup(html_text, "html.parser")
    title_tag = soup.find("meta", attrs={"property": "og:title"})
    title = (title_tag.get("content") if title_tag else None) or (soup.title.get_text(" ") if soup.title else "")
    desc_tag = soup.find("meta", attrs={"name": "description"}) or soup.find("meta", attrs={"property": "og:description"})
    description = desc_tag.get("content", "") if desc_tag else ""
    published = None
    for attr, value in _DATE_META:
        tag = soup.find("meta", attrs={attr: value})
        published = _parse_date(tag.get("content") if tag else None, now)
        if published:
            break
    if published is None:
        time_tag = soup.find("time", attrs={"datetime": True})
        published = _parse_date(time_tag.get("datetime") if time_tag else None, now)
    for tag in soup.find_all(_DROP):
        tag.decompose()
    root = soup.find("article") or soup.find("main") or soup.body or soup
    blocks = [b.get_text(" ") for b in root.find_all(["h1", "h2", "h3", "p", "li"])]
    text = " ".join(blocks) if blocks else root.get_text(" ")
    return ExtractedPage(title=clean(str(title), 300), description=clean(str(description), 500),
                         published_at=published, text=clean(text, MAX_PAGE_TEXT))
