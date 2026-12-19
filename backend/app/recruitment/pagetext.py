"""Visible text and links of an untrusted HTML page for recruitment extraction. Hidden content (display:none,
aria-hidden, `hidden`, comments, scripts, templates, noscript) is dropped so invisible instructions never reach the
rules or a model. Pure function: no network, no execution."""

from __future__ import annotations

import json
import re
import warnings
from dataclasses import dataclass, field
from urllib.parse import parse_qsl, urljoin, urlsplit

from bs4 import BeautifulSoup, Comment, MarkupResemblesLocatorWarning

from app.agents.web import decode
from app.normalization import normalize_url

MAX_TEXT = 18_000
_HIDDEN_STYLE = re.compile(r"display\s*:\s*none|visibility\s*:\s*hidden|font-size\s*:\s*0|opacity\s*:\s*0(?:\.0+)?\b", re.I)
_DROP = ("script", "style", "noscript", "template", "svg", "iframe", "head")
_BLOCK = ("p", "li", "h1", "h2", "h3", "h4", "h5", "h6", "div", "section", "td", "th", "dd", "dt", "blockquote", "button", "label")


@dataclass
class PageText:
    title: str | None
    site_name: str | None
    canonical: str | None
    published: str | None
    text: str
    links: list[tuple[str, str]] = field(default_factory=list)   # (anchor text, absolute https URL)
    org_names: list[str] = field(default_factory=list)            # JSON-LD Organization names
    has_form: bool = False
    hidden_removed: int = 0


def _meta(soup, *pairs) -> str | None:
    for attr, value in pairs:
        tag = soup.find("meta", attrs={attr: value})
        if tag and tag.get("content"):
            return str(tag["content"]).strip()[:300] or None
    return None


def https_url(value: str, base: str = "") -> str | None:
    try:
        url = urljoin(base, value)
        parts = urlsplit(url)
        secret_keys = {"token", "access_token", "key", "api_key", "secret", "signature", "password", "session"}
        if (parts.scheme == "https" and len(url) <= 600
                and not any(key.lower() in secret_keys for key, _ in parse_qsl(parts.query))):
            return normalize_url(url)
    except ValueError:
        pass
    return None


def page_text(content: bytes, content_type: str | None, base_url: str) -> PageText:
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", MarkupResemblesLocatorWarning)
        soup = BeautifulSoup(decode(content, content_type), "html.parser")
    title = (soup.title.get_text(" ", strip=True)[:300] if soup.title else None) or _meta(soup, ("property", "og:title"))
    site = _meta(soup, ("property", "og:site_name"), ("name", "application-name"))
    canon_tag = soup.find("link", rel="canonical")
    canonical = https_url(canon_tag["href"], base_url) if canon_tag and canon_tag.get("href") else None
    published = _meta(soup, ("property", "article:published_time"), ("itemprop", "datePublished"))
    orgs: list[str] = []
    for tag in soup.find_all("script", type="application/ld+json"):
        try:
            data = json.loads(tag.string or "")
        except (ValueError, RecursionError):
            continue
        for node in (data if isinstance(data, list) else [data]):
            if isinstance(node, dict) and str(node.get("@type", "")).lower() in ("organization", "corporation", "localbusiness"):
                name = node.get("name")
                if isinstance(name, str) and 2 <= len(name) <= 120:
                    orgs.append(name.strip())
    removed = 0
    for c in soup.find_all(string=lambda s: isinstance(s, Comment)):
        c.extract()
        removed += 1
    for tag in soup.find_all(_DROP):
        tag.decompose()
    for tag in soup.find_all(True):
        if tag.attrs is None:
            continue
        if tag.get("hidden") is not None or str(tag.get("aria-hidden", "")).lower() == "true" \
                or _HIDDEN_STYLE.search(str(tag.get("style", ""))):
            tag.decompose()
            removed += 1
    for nav in soup.find_all(["nav", "footer"]):
        nav.decompose()
    has_form = any(re.search(r"\b(apply|application|join|collab|ambassador|creator)\b", " ".join((
        form.get_text(" ", strip=True), str(form.get("id", "")), str(form.get("action", "")),
        " ".join(str(i.get("name", "")) for i in form.find_all("input")),
    )), re.I) for form in soup.find_all("form"))
    links: list[tuple[str, str]] = []
    for a in soup.find_all("a", href=True):
        href = https_url(str(a["href"]).strip(), base_url)
        if href:
            links.append((a.get_text(" ", strip=True)[:120], href))
    for node in soup.find_all(string=True):
        node.replace_with(" ".join(node.split()))
    for block in soup.find_all((*_BLOCK, "br")):
        block.insert_before("\n")
        if block.name != "br":
            block.insert_after("\n")
    lines: list[str] = []
    for value in soup.get_text(" ").splitlines():
        line = " ".join(value.split())
        if line and (not lines or lines[-1] != line):
            lines.append(line)
    text = "\n".join(lines)
    return PageText(title, site, canonical, published, text[:MAX_TEXT], links[:200], orgs[:5], has_form, removed)
