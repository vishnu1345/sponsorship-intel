"""Pure unit tests for registry normalization (no database)."""

import pytest

from app.normalization import (
    canonical_domain,
    normalize_country_code,
    normalize_language_code,
    normalize_name,
    normalize_url,
    source_identity_url,
)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("boAt", "boat"),
        ("  Mamaearth  ", "mamaearth"),
        ("H&M", "h and m"),
        ("H & M", "h and m"),
        ("Dr. Reddy's", "dr reddy s"),
        ("ＺＩＶＡＭＥ", "zivame"),  # full-width (NFKC)
        ("Straße", "strasse"),  # casefold
        ("boAt---Lifestyle", "boat lifestyle"),
    ],
)
def test_normalize_name(raw, expected):
    assert normalize_name(raw) == expected


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("HTTPS://WWW.Example.COM", "https://www.example.com/"),
        ("https://example.com:443/a?b=1#frag", "https://example.com/a?b=1"),
        ("http://example.com:80/", "http://example.com/"),
        ("https://example.com:8443/feed", "https://example.com:8443/feed"),
        ("https://example.com./x", "https://example.com/x"),
        ("https://bücher.de/", "https://xn--bcher-kva.de/"),
        ("  https://example.com/Path/  ", "https://example.com/Path/"),
    ],
)
def test_normalize_url_accepts_and_normalizes(raw, expected):
    assert normalize_url(raw) == expected


@pytest.mark.parametrize(
    "raw",
    [
        "", "example.com", "ftp://example.com/", "javascript:alert(1)", "file:///etc/passwd",
        "https://user:pw@example.com/", "https://127.0.0.1/", "http://[::1]/", "http://10.0.0.5/",
        "http://localhost/", "http://api.localhost/", "http://printer.local/", "http://intranet/",
        "https://exa mple.com/", "https://example.com/\nx", "https://-bad-.com/", "https://example.123/",
        "https://example.com:99999/", "https://" + "a" * 2050 + ".com/",
    ],
)
def test_normalize_url_rejects(raw):
    with pytest.raises(ValueError):
        normalize_url(raw)


def test_canonical_domain_strips_only_www():
    assert canonical_domain("https://www.boat-lifestyle.com/") == "boat-lifestyle.com"
    assert canonical_domain("https://shop.brand.com/") == "shop.brand.com"


def test_source_identity_is_scheme_www_and_trailing_slash_insensitive():
    a = source_identity_url(normalize_url("https://www.example.com/feed/"))
    b = source_identity_url(normalize_url("http://example.com/feed"))
    assert a == b == "example.com/feed"
    assert source_identity_url(normalize_url("https://example.com")) == "example.com/"
    assert source_identity_url(normalize_url("https://example.com/feed?x=1")) != a


def test_country_and_language_codes():
    assert normalize_country_code(" in ") == "IN"
    assert normalize_language_code("EN") == "en"
    assert normalize_language_code("en_in") == "en-IN"
    for bad in ("XX", "IND", "1N"):
        with pytest.raises(ValueError):
            normalize_country_code(bad)
    for bad in ("english", "zz", "en-XX", "e"):
        with pytest.raises(ValueError):
            normalize_language_code(bad)
