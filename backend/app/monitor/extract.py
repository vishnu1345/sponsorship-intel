"""Bounded, deterministic parsing of public HTML and sitemaps; no scripts are executed."""
import hashlib
import json
import re
from urllib.parse import urlsplit
from xml.etree import ElementTree

from bs4 import BeautifulSoup

from app.agents.untrusted import looks_like_injection
from app.agents.web import decode
from app.evidence.text import clean_observed_text, comparison_text
from app.recruitment.adapter import BLOCK_RX, Rejected
from app.recruitment.extract import analyse, sentences
from app.recruitment.pagetext import https_url, page_text
from app.monitor.policy import kind_for, monitor_url, url_key

SNAPSHOT_VERSION = "1"
MAX_ITEMS = 120
MAX_QUOTE = 400
_VOLATILE = re.compile(r"\b(?:cookie preferences|accept all cookies|cookie consent|all rights reserved|last updated|last modified|sign up for our newsletter|loading\.\.\.|\d{1,2}:\d{2}(?::\d{2})?\s*(?:AM|PM)?)\b", re.I)
_LAUNCH = re.compile(r"(?:^introducing\s+\S|\b(?:has launched|we launched|we are launching|launches|announces? (?:its |our |a )?new|unveils? (?:its |our |a )?new)\b)", re.I)
_CAMPAIGN = re.compile(r"\b(?:campaign|brand initiative|brand film)\b", re.I)
_NEGATIVE = re.compile(r"\b(?:not|never|could|might|would|may|rumou?r|example|if|upcoming?)\b", re.I)


def stable(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def sitemap_links(content, domain):
    if len(content) > 2_000_000 or re.search(rb"<!\s*(?:DOCTYPE|ENTITY)", content, re.I) or b"\x00" in content:
        raise Rejected("unsafe_sitemap")
    try:
        root = ElementTree.fromstring(content)
    except ElementTree.ParseError:
        raise Rejected("invalid_sitemap") from None
    tag = root.tag.rsplit("}", 1)[-1]
    if tag not in ("urlset", "sitemapindex"):
        raise Rejected("invalid_sitemap")
    links = set()
    for node in root[:10000]:
        direct = next((c.text for c in node if c.tag.rsplit("}", 1)[-1] == "loc"), None)
        url = monitor_url(direct, domain) if direct else None
        if url and kind_for(url) and (tag != "sitemapindex" or kind_for(url) == "sitemap"):
            links.add(url)
    return sorted(links, key=lambda u: (priority(kind_for(u)), u))[:300]


def priority(kind):
    return {"home": 0, "partnership": 1, "sitemap": 2, "collection": 3, "campaign": 4, "product": 5}.get(kind, 6)


def tidy(value):
    if not isinstance(value, str):
        return ""
    text = " ".join(clean_observed_text(value, MAX_QUOTE).split())
    return "" if _VOLATILE.search(text) or looks_like_injection(text) else text


def json_nodes(soup):
    queue = []
    for tag in soup.find_all("script", type="application/ld+json", limit=30):
        try:
            queue.append(json.loads(tag.string or ""))
        except (ValueError, RecursionError):
            continue
    for _ in range(1500):
        if not queue:
            return
        node = queue.pop()
        if isinstance(node, list):
            queue.extend(node[:300])
        elif isinstance(node, dict):
            yield node
            queue.extend(node[k] for k in ("@graph", "itemListElement", "item", "mainEntity", "hasVariant") if k in node)


def extract_page(content, content_type, url, domain, now):
    soup = BeautifulSoup(decode(content, content_type), "html.parser")
    page = page_text(content, content_type, url)
    if BLOCK_RX.search((page.title or "") + " " + page.text[:500]):
        raise Rejected("restricted_page")
    if len(page.text.strip()) < 40:
        raise Rejected("insufficient_visible_content")
    if looks_like_injection(page.text):
        raise Rejected("untrusted_instruction")
    title = tidy(page.title) or ""
    links = set()
    for a in soup.find_all("a", href=True, limit=2500):
        target = monitor_url(a["href"], domain, url)
        if target and kind_for(target) and url_key(target) != url_key(url):
            links.add(target)
    entries = {}
    for node in json_nodes(soup):
        if str(node.get("isAccessibleForFree", "")).lower() == "false":
            raise Rejected("restricted_page")
        types = node.get("@type", [])
        types = [types] if isinstance(types, str) else types
        if not isinstance(types, list) or "Product" not in types:
            continue
        name = tidy(node.get("name"))
        product_url = monitor_url(node.get("url") or url, domain, url) if isinstance(node.get("url") or url, str) else None
        if not name or not product_url or kind_for(product_url) != "product":
            continue
        key = "product:" + url_key(product_url)
        sku = tidy(node.get("sku"))[:100]
        entries[key] = {"kind": "product", "quote": name, "url": url_key(product_url), "sku": sku}
        links.add(product_url)
    # Anchor labels are visible source assertions of a listing, not launch announcements.
    for tag in soup.find_all(["header", "nav", "footer", "aside", "script", "style", "template", "noscript", "iframe"]):
        tag.decompose()
    for tag in soup.find_all(True):
        if tag.attrs is not None and (tag.has_attr("hidden") or str(tag.get("aria-hidden", "")).lower() == "true" or
                re.search(r"display\s*:\s*none|visibility\s*:\s*hidden|cookie[-_ ]?(?:banner|consent)", str(tag.attrs), re.I)):
            tag.decompose()
    for a in soup.find_all("a", href=True, limit=2000):
        target = monitor_url(a["href"], domain, url)
        name = tidy(a.get_text(" ", strip=True))
        kind = kind_for(target) if target else None
        if kind in ("product", "collection") and 3 <= len(name) <= 180 and not re.fullmatch(r"(?:shop|view|buy|learn|see|explore)(?:\s+\w+){0,2}", name, re.I):
            entries.setdefault(kind + ":" + url_key(target), {"kind": kind, "quote": name, "url": url_key(target)})
    if kind_for(url) in ("product", "collection") and title:
        kind = kind_for(url)
        entries.setdefault(kind + ":" + url_key(url), {"kind": kind, "quote": title, "url": url_key(url)})
    for line in sentences(page.text):
        quote = tidy(line)
        if not quote or _NEGATIVE.search(quote):
            continue
        kind = "campaign" if _CAMPAIGN.search(quote) else "launch" if _LAUNCH.search(quote) else None
        if kind and len(quote) >= 15:
            entries[kind + ":" + stable(comparison_text(quote))[:24]] = {"kind": kind, "quote": quote, "url": url_key(url)}
    finding = analyse(page, url, now)
    if finding.recruitment and finding.official and finding.publisher_role == "brand" and finding.quote:
        quote = tidy(finding.quote)
        application = https_url(finding.application_url, url) if finding.application_url else None
        if application and urlsplit(application).query:
            application = None
        if quote:
            key = "program:" + finding.signal_type + ":" + url_key(application or url)
            details = list(dict.fromkeys(q for q in map(tidy, [*finding.requirement_quotes, finding.availability_quote, finding.deadline_quote, finding.application_quote]) if q))
            requirements = {}
            if finding.followers_quote and tidy(finding.followers_quote) and finding.min_followers is not None:
                requirements["min_followers"] = finding.min_followers
            if finding.deliverables_quote and tidy(finding.deliverables_quote):
                requirements["deliverables"] = finding.deliverables
            if application and tidy(finding.application_quote):
                requirements["application_url"] = application
            entries[key] = {"kind": "program", "quote": quote, "url": url_key(application or url), "signal_type": finding.signal_type,
                            "availability": finding.availability, "requirements": details, "requirement_values": requirements,
                            "deadline": finding.deadline.isoformat() if finding.deadline else None}
    ordered = {k: entries[k] for k in sorted(entries, key=lambda k: (entries[k]["kind"] == "product", k))[:MAX_ITEMS]}
    canonical = monitor_url(page.canonical, domain, url) if page.canonical else None
    if canonical and kind_for(canonical) != kind_for(url):
        canonical = None
    return {"title": title, "items": ordered, "complete": len(entries) <= MAX_ITEMS, "canonical": canonical,
            "links": sorted(links, key=lambda u: (priority(kind_for(u)), u))[:300]}


def normalized_item(item):
    normalized = dict(item)
    normalized["quote"] = comparison_text(item["quote"])
    if "requirements" in item:
        normalized["requirements"] = sorted(comparison_text(q) for q in item["requirements"])
    return normalized


def snapshot_fingerprint(items):
    return stable({k: normalized_item(v) for k, v in items.items()})


def change_set(previous, current):
    old, new = previous["items"], current["items"]
    changes = [("added", k, None, new[k]) for k in sorted(new.keys() - old.keys())]
    changes += [("modified", k, old[k], new[k]) for k in sorted(new.keys() & old.keys()) if normalized_item(old[k]) != normalized_item(new[k])]
    if previous["complete"] and current["complete"]:
        changes += [("removed", k, old[k], None) for k in sorted(old.keys() - new.keys())]
    return changes
