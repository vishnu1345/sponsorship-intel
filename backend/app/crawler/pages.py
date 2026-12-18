"""Phase 15C: ingestion beyond RSS (news sitemaps, listing pages) and article text extraction.

Everything fetched here is UNTRUSTED: HTML/XML is parsed (never rendered or executed), sizes are bounded by the
fetcher, XML with a DOCTYPE/ENTITY declaration is refused, and only http(s) links on the source's own host are
followed. Pages are reached through the crawler's SSRF-pinned fetcher after a robots.txt check (callers).
Paywalled or access-restricted pages (JSON-LD `isAccessibleForFree: false`) are never stored as text.
"""

from __future__ import annotations

import html
import json
import re
import time
import warnings
from dataclasses import dataclass
from datetime import UTC, datetime
from urllib.parse import urljoin, urlsplit
from xml.etree import ElementTree

from bs4 import BeautifulSoup, MarkupResemblesLocatorWarning

from app.agents.web import _parse_date, decode
from app.crawler.parse import RawEntry

MAX_TEXT_CHARS = 20_000
MIN_TEXT_CHARS = 300          # below this the page has no usable article body (teaser, paywall, app shell)
MAX_LINK_PATTERN = 200
ARTICLE_TYPES = {"newsarticle", "article", "blogposting", "reportagenewsarticle", "pressrelease", "analysisnewsarticle"}
_XML_DECL_DANGER = re.compile(rb"<!(DOCTYPE|ENTITY)", re.IGNORECASE)
_CDATA = re.compile(r"^\s*<!\[CDATA\[(.*?)\]\]>\s*$", re.DOTALL)
_WS = re.compile(r"\s+")
_DROP = ("script", "style", "noscript", "template", "iframe", "object", "svg", "nav", "footer", "header",
         "aside", "form", "button", "select", "input", "figure", "figcaption")


class PageParseError(Exception):
    pass


def _tag(el) -> str:
    return el.tag.rsplit("}", 1)[-1].lower()


def _text(value: str | None) -> str | None:
    if not value:
        return None
    value = html.unescape(value)            # some sitemaps double-escape (e.g. "&lt;![CDATA[ ... ]]&gt;")
    m = _CDATA.match(value)
    if m:
        value = m.group(1)
    value = _WS.sub(" ", html.unescape(value)).strip()
    return value or None


def _struct(dt: datetime | None) -> time.struct_time | None:
    return dt.astimezone(UTC).timetuple() if dt else None


# ------------------------------------------------------------------------------------------- sitemaps
@dataclass(frozen=True)
class SitemapItem:
    url: str
    title: str | None
    published_at: datetime | None


def parse_sitemap(content: bytes, now: datetime, max_items: int) -> tuple[list[SitemapItem], int]:
    """A <urlset> (Google News extension optional). Returns (items newest first, total <url> count).
    A <sitemapindex> is refused: configure the child sitemap URL instead (bounded, explicit)."""
    if _XML_DECL_DANGER.search(content[:4096]):
        raise PageParseError("XML with DOCTYPE/ENTITY declarations is not accepted")
    try:
        root = ElementTree.fromstring(content)
    except ElementTree.ParseError as exc:
        raise PageParseError(f"malformed XML ({exc.__class__.__name__})") from None
    if _tag(root) == "sitemapindex":
        raise PageParseError("sitemap index: register a child news sitemap URL instead")
    if _tag(root) != "urlset":
        raise PageParseError(f"not a sitemap (<{_tag(root)[:30]}>)")
    items: list[SitemapItem] = []
    total = 0
    for url_el in root:
        if _tag(url_el) != "url":
            continue
        total += 1
        loc = title = None
        published = None
        for el in url_el.iter():
            t = _tag(el)
            if t == "loc" and loc is None:
                loc = (el.text or "").strip()
            elif t == "title" and title is None:
                title = _text(el.text)
            elif t == "publication_date" and published is None:
                published = _parse_date(el.text, now)
            elif t == "lastmod" and published is None:
                published = _parse_date(el.text, now)
        if loc and urlsplit(loc).scheme in ("http", "https"):
            items.append(SitemapItem(loc, title, published))
    items.sort(key=lambda i: i.published_at or datetime.min.replace(tzinfo=UTC), reverse=True)
    return items[:max_items], total


def sitemap_entries(items: list[SitemapItem]) -> list[RawEntry]:
    return [RawEntry(title=i.title, summary=None, link=i.url, entry_id=i.url, published_parsed=_struct(i.published_at),
                     published_raw=i.published_at.isoformat() if i.published_at else None) for i in items]


# ------------------------------------------------------------------------------------------- listings
def compile_link_pattern(pattern: str | None) -> re.Pattern | None:
    """Operator-configured regex selecting article links on a listing page (validated, bounded)."""
    if not pattern:
        return None
    if len(pattern) > MAX_LINK_PATTERN:
        raise ValueError("link_pattern too long")
    return re.compile(pattern)


def listing_links(content: bytes, content_type: str | None, base_url: str, pattern: re.Pattern | None,
                  max_items: int) -> list[str]:
    """Article links on a public listing page (same host only, http/https, de-duplicated, in page order)."""
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", MarkupResemblesLocatorWarning)
        soup = BeautifulSoup(decode(content, content_type), "html.parser")
    host = urlsplit(base_url).hostname
    out: list[str] = []
    for a in soup.find_all("a", href=True):
        url = urljoin(base_url, str(a["href"]).strip()).split("#", 1)[0]
        parts = urlsplit(url)
        if parts.scheme not in ("http", "https") or parts.hostname != host or url in out:
            continue
        path = parts.path or "/"
        if pattern is not None:
            if not pattern.search(path):
                continue
        elif path.count("/") < 2 or len(path) < 20:  # default: deep paths only (articles, not sections)
            continue
        out.append(url)
        if len(out) >= max_items:
            break
    return out


# ------------------------------------------------------------------------------------------- articles
@dataclass(frozen=True)
class ArticlePage:
    title: str | None
    description: str | None
    published_at: datetime | None
    text: str | None
    extractor: str | None        # jsonld | paragraphs | meta
    accessible: bool             # False: the page declares restricted access (paywall); text is never kept
    json_ld_type: str | None


def _json_ld_articles(soup) -> list[dict]:
    found = []
    for tag in soup.find_all("script", attrs={"type": "application/ld+json"}):
        try:
            data = json.loads(tag.string or tag.get_text() or "")
        except (ValueError, TypeError):
            continue
        stack = data if isinstance(data, list) else [data]
        while stack:
            item = stack.pop(0)
            if isinstance(item, list):
                stack.extend(item)
                continue
            if not isinstance(item, dict):
                continue
            if "@graph" in item and isinstance(item["@graph"], list):
                stack.extend(item["@graph"])
            types = item.get("@type")
            types = [types] if isinstance(types, str) else types if isinstance(types, list) else []
            if any(str(t).lower() in ARTICLE_TYPES for t in types):
                found.append(item)
    return found


def _bounded(text: str | None, limit: int) -> str | None:
    if not text:
        return None
    text = _WS.sub(" ", html.unescape(text)).strip()
    return text[:limit] if text else None


def extract_article(content: bytes, content_type: str | None, now: datetime) -> ArticlePage:
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", MarkupResemblesLocatorWarning)
        soup = BeautifulSoup(decode(content, content_type), "html.parser")
    ld = _json_ld_articles(soup)
    art = ld[0] if ld else {}
    accessible = not any(str(a.get("isAccessibleForFree", "true")).lower() in ("false", "0") for a in ld)

    def meta(*keys) -> str | None:
        for attr, value in keys:
            tag = soup.find("meta", attrs={attr: value})
            if tag and tag.get("content"):
                return str(tag["content"])
        return None

    title = _bounded(str(art.get("headline") or "") or meta(("property", "og:title"))
                     or (soup.title.get_text(" ") if soup.title else None), 500)
    description = _bounded(str(art.get("description") or "") or meta(("property", "og:description"),
                                                                       ("name", "description")), 2000)
    published = _parse_date(str(art.get("datePublished") or ""), now) or _parse_date(
        meta(("property", "article:published_time"), ("itemprop", "datePublished")), now)
    body = art.get("articleBody")
    text, extractor = None, None
    if isinstance(body, str) and len(body.strip()) >= MIN_TEXT_CHARS:
        text, extractor = _bounded(BeautifulSoup(body, "html.parser").get_text(" "), MAX_TEXT_CHARS), "jsonld"
    else:
        for tag in soup.find_all(_DROP):
            tag.decompose()
        root = soup.find("article") or soup.find("main") or soup.body or soup
        paras = [p.get_text(" ", strip=True) for p in root.find_all("p")]
        joined = " ".join(p for p in paras if len(p) >= 40)
        if len(joined) >= MIN_TEXT_CHARS:
            text, extractor = _bounded(joined, MAX_TEXT_CHARS), "paragraphs"
        elif description:
            extractor = "meta"
    if not accessible:
        text = None
    types = art.get("@type")
    return ArticlePage(title, description, published, text, extractor, accessible,
                       (types if isinstance(types, str) else ",".join(map(str, types or [])))[:60] or None)


def page_entry(url: str, page: ArticlePage) -> RawEntry:
    return RawEntry(title=page.title, summary=page.description, link=url, entry_id=url,
                    published_parsed=_struct(page.published_at),
                    published_raw=page.published_at.isoformat() if page.published_at else None)
