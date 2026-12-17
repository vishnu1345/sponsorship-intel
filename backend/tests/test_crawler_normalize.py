"""Pure normalization and parsing tests (no DB, no network)."""

import time
from datetime import UTC, datetime

import pytest

from app.crawler.normalize import (
    SUMMARY_MAX,
    TITLE_MAX,
    ArticleCandidate,
    InvalidEntry,
    clean_text,
    content_hash,
    normalize_article_url,
    normalize_entry,
    strip_tracking_params,
    to_utc,
)
from app.crawler.parse import FeedParseError, RawEntry, parse_feed
from tests.crawler_helpers import ATOM_FEED, EMPTY_RSS, RSS_FEED, rss_with_items

NOW = datetime(2026, 12, 17, 12, 0, tzinfo=UTC)
BASE = "https://news.example.com/feeds/business.xml"


# --- text ----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("<p>Hello <b>world</b></p>", "Hello world"),
        ("A &amp;amp; B", "A & B"),  # double-escaped feed text
        ("Fish &amp; Chips", "Fish & Chips"),
        ("tab\tand\nnewline   runs", "tab and newline runs"),
        ("non breaking", "non breaking"),
        ("<script>alert(1)</script>Safe<style>p{}</style> text", "Safe text"),
        ("Zero​width", "Zerowidth"),
        ("Profits < 5% and > 2%", "Profits < 5% and > 2%"),
        ("https://example.com/looks-like-a-url", "https://example.com/looks-like-a-url"),
        ("   ", None),
        ("<p> </p>", None),
        (None, None),
    ],
)
def test_clean_text(raw, expected):
    assert clean_text(raw, 500) == expected


def test_clean_text_truncates_at_word_boundary():
    text = ("word " * 200).strip()
    out = clean_text(text, 100)
    assert len(out) <= 100 and out.endswith("…") and not out[:-1].endswith(" ")
    assert out.startswith("word word")


# --- URLs ----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("link", "expected_normalized"),
    [
        ("https://News.Example.com/a?utm_source=x&id=7&UTM_Medium=y#frag", "https://news.example.com/a?id=7"),
        ("/2026/story", "https://news.example.com/2026/story"),
        ("story-2", "https://news.example.com/feeds/story-2"),
        ("//cdn.example.net/x", "https://cdn.example.net/x"),
        ("https://news.example.com:443/a/?b=2&a=1", "https://news.example.com/a/?b=2&a=1"),  # order kept
        ("https://news.example.com/a?fbclid=1&gclid=2", "https://news.example.com/a"),
        ("https://news.example.com/a?ref=home", "https://news.example.com/a?ref=home"),  # not a known tracker
        ("https://news.example.com/A%20b", "https://news.example.com/A%20b"),  # path case/encoding kept
    ],
)
def test_normalize_article_url(link, expected_normalized):
    original, normalized = normalize_article_url(link, BASE)
    assert normalized == expected_normalized
    assert original.startswith("https://")


def test_original_url_preserved_separately():
    original, normalized = normalize_article_url("https://news.example.com/a?utm_source=x#c", BASE)
    assert original == "https://news.example.com/a?utm_source=x#c"
    assert normalized == "https://news.example.com/a"


@pytest.mark.parametrize("link", ["javascript:alert(1)", "mailto:x@example.com", "http://127.0.0.1/a",
                                  "http://localhost/a", "ftp://example.com/a", "https://user:pw@example.com/"])
def test_unusable_article_urls_rejected(link):
    with pytest.raises(ValueError):
        normalize_article_url(link, BASE)


def test_strip_tracking_params_keeps_raw_encoding():
    assert strip_tracking_params("q=a%20b&utm_campaign=z&x=") == "q=a%20b&x="
    assert strip_tracking_params("") == ""


# --- dates ---------------------------------------------------------------------------------


def test_dates_converted_to_utc_and_invalid_become_none():
    assert to_utc(time.strptime("2026-12-15 04:30:00", "%Y-%m-%d %H:%M:%S"), NOW) == datetime(2026, 12, 15, 4, 30, tzinfo=UTC)
    assert to_utc(None, NOW) is None
    assert to_utc(time.strptime("1970-01-01", "%Y-%m-%d"), NOW) is None  # implausibly old
    assert to_utc(time.strptime("2027-06-01", "%Y-%m-%d"), NOW) is None  # far future


def test_content_hash_deterministic_and_not_unique_by_design():
    a = content_hash("Title", "Summary")
    assert a == content_hash("Title", "Summary") and len(a) == 64
    assert a != content_hash("Title", None)
    assert content_hash("Title", None) == content_hash("Title", "")


# --- parsing -----------------------------------------------------------------------------


def test_parse_rss_and_normalize_entries():
    feed = parse_feed(RSS_FEED, BASE, max_entries=100)
    assert feed.feed_format.startswith("rss") and feed.total_entries == 4
    out = [normalize_entry(e, BASE, NOW) for e in feed.entries]
    first, relative, no_title, no_link = out
    assert isinstance(first, ArticleCandidate)
    assert first.title == "Brand X launches new campaign & contest"
    assert first.summary == "Brand X announced a creator programme."
    assert first.normalized_url == "https://news.example.com/2026/brand-x?id=42"
    assert first.url == "https://news.example.com/2026/brand-x?utm_source=rss&id=42#top"
    assert first.external_id == "bx-42"
    assert first.published_at == datetime(2026, 12, 15, 4, 30, tzinfo=UTC)  # +0530 -> UTC
    assert isinstance(relative, ArticleCandidate)
    assert relative.normalized_url == "https://news.example.com/2026/relative-story"
    assert relative.published_at is None  # invalid date -> NULL, never invented
    assert relative.summary is None
    assert isinstance(no_title, InvalidEntry) and no_title.reason == "missing title"
    assert isinstance(no_link, InvalidEntry) and no_link.reason == "missing link"


def test_well_formed_feed_with_content_type_is_not_bozo():
    feed = parse_feed(RSS_FEED, BASE, max_entries=10, content_type="application/rss+xml; charset=utf-8")
    assert feed.bozo is False


def test_parse_atom():
    base = "https://atom.example.org/feed.xml"
    feed = parse_feed(ATOM_FEED, base, max_entries=100)
    assert feed.feed_format.startswith("atom") and feed.total_entries == 2
    one, two = (normalize_entry(e, base, NOW) for e in feed.entries)
    assert one.title == "Atom entry one" and one.summary == "First summary"
    assert one.external_id == "urn:uuid:entry-1"
    assert one.published_at == datetime(2026, 12, 16, 5, 30, tzinfo=UTC)
    assert two.normalized_url == "https://atom.example.org/posts/2"  # relative href resolved
    assert two.published_at is None  # only <updated>: not treated as publication date


def test_empty_feed_is_valid_with_no_entries():
    feed = parse_feed(EMPTY_RSS, BASE, max_entries=10)
    assert feed.total_entries == 0 and feed.entries == []


@pytest.mark.parametrize("body", [b"", b"   ", b"<html><body>Not a feed</body></html>", b"\x00\x01garbage{",
                                  b'{"json": true}'])
def test_unparseable_responses_rejected(body):
    with pytest.raises(FeedParseError):
        parse_feed(body, BASE, max_entries=10)


def test_entity_declarations_rejected():
    xxe = (b'<?xml version="1.0"?><!DOCTYPE r [<!ENTITY x SYSTEM "file:///etc/passwd">]>'
           b'<rss version="2.0"><channel><item><title>&x;</title><link>https://a.example.com/</link></item></channel></rss>')
    with pytest.raises(FeedParseError, match="entity"):
        parse_feed(xxe, BASE, max_entries=10)


def test_entry_limit_applied():
    feed = parse_feed(rss_with_items(*[f"https://news.example.com/{i}" for i in range(7)]), BASE, max_entries=3)
    assert feed.total_entries == 7 and len(feed.entries) == 3


def test_overlong_fields_truncated():
    entry = RawEntry(title="t" * 2000, summary="s " * 5000, link="https://news.example.com/x", entry_id="i" * 5000,
                     published_parsed=None, published_raw=None)
    c = normalize_entry(entry, BASE, NOW)
    assert len(c.title) <= TITLE_MAX and len(c.summary) <= SUMMARY_MAX and len(c.external_id) == 1024
