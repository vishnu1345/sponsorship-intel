"""Normalization and validation for shared registry data (brands, aliases, sources).

These functions are the single implementation used by the API and the seed script, so
identity comparisons are always made on identically normalized values.
"""

import ipaddress
import re
import unicodedata
from urllib.parse import urlsplit

import pycountry

URL_MAX_LENGTH = 2048
_NON_ALNUM = re.compile(r"[\W_]+", re.UNICODE)
_WHITESPACE_OR_CONTROL = re.compile(r"[\s\x00-\x1f\x7f]")
_BLOCKED_HOST_SUFFIXES = (".localhost", ".local", ".internal", ".lan", ".home.arpa", ".intranet", ".corp")
_DEFAULT_PORTS = {"http": 80, "https": 443}


# --- names -----------------------------------------------------------------------------


def normalize_name(value: str) -> str:
    """Comparison form of a brand name or alias.

    NFKC -> casefold -> '&' to ' and ' -> every run of non-alphanumerics to one space -> trim.
    "boAt" -> "boat", "H&M" / "H & M" -> "h and m", "Dr. Reddy's" -> "dr reddy s".
    Deliberately does NOT strip legal suffixes (Pvt Ltd, Inc) or merge spellings: that is
    entity resolution, deferred to a later phase.
    """
    text = unicodedata.normalize("NFKC", value).casefold().replace("&", " and ")
    return _NON_ALNUM.sub(" ", text).strip()


# --- URLs ------------------------------------------------------------------------------


def _normalize_host(host: str) -> str:
    host = host.strip().rstrip(".").lower()
    if not host:
        raise ValueError("URL must include a host name")
    try:
        ipaddress.ip_address(host.strip("[]"))
    except ValueError:
        pass
    else:
        raise ValueError("IP-address URLs are not accepted; use the public domain name")
    try:
        host = host.encode("idna").decode("ascii")
    except UnicodeError as exc:
        raise ValueError("URL host is not a valid domain name") from exc
    if host == "localhost" or host.endswith(_BLOCKED_HOST_SUFFIXES) or "." not in host:
        raise ValueError("URL must use a public domain name")
    labels = host.split(".")
    if any(not label or len(label) > 63 or not re.fullmatch(r"[a-z0-9-]+", label)
           or label.startswith("-") or label.endswith("-") for label in labels):
        raise ValueError("URL host is not a valid domain name")
    if not re.fullmatch(r"[a-z][a-z0-9-]*", labels[-1]):
        raise ValueError("URL host must end in a valid top-level domain")
    return host


def normalize_url(value: str) -> str:
    """Validate and normalize a public http(s) URL.

    - http/https only, no credentials, no whitespace/control characters, <= 2048 chars
    - host lowercased, IDNA-encoded, trailing dot removed; IP literals and local/internal
      names rejected (registration-time SSRF hygiene; crawlers must re-check at fetch time)
    - default ports dropped, empty path -> "/", fragment dropped; path and query preserved
    """
    raw = value.strip()
    if not raw:
        raise ValueError("URL must not be empty")
    if len(raw) > URL_MAX_LENGTH:
        raise ValueError(f"URL must be at most {URL_MAX_LENGTH} characters")
    if _WHITESPACE_OR_CONTROL.search(raw):
        raise ValueError("URL must not contain spaces or control characters")
    try:
        parts = urlsplit(raw)
        port = parts.port
    except ValueError as exc:
        raise ValueError("URL is malformed") from exc
    scheme = parts.scheme.lower()
    if scheme not in _DEFAULT_PORTS:
        raise ValueError("URL must start with http:// or https://")
    if parts.username is not None or parts.password is not None:
        raise ValueError("URLs with embedded credentials are not accepted")
    host = _normalize_host(parts.hostname or "")
    port_part = "" if port is None or port == _DEFAULT_PORTS[scheme] else f":{port}"
    path = parts.path or "/"
    query = f"?{parts.query}" if parts.query else ""
    return f"{scheme}://{host}{port_part}{path}{query}"


def url_host(normalized_url: str) -> str:
    return urlsplit(normalized_url).hostname or ""


def canonical_domain(normalized_url: str) -> str:
    """Host of a normalized URL without a leading 'www.'. Subdomains are otherwise kept
    (no public-suffix reduction): 'shop.brand.com' stays distinct from 'brand.com'."""
    host = url_host(normalized_url)
    return host.removeprefix("www.")


def source_identity_url(normalized_url: str) -> str:
    """Scheme-insensitive identity of a source URL used for duplicate detection:
    host without 'www.' + port + path without trailing slash (root stays '/') + query."""
    parts = urlsplit(normalized_url)
    port = f":{parts.port}" if parts.port else ""
    path = parts.path.rstrip("/") or "/"
    query = f"?{parts.query}" if parts.query else ""
    return f"{canonical_domain(normalized_url)}{port}{path}{query}"


# --- ISO codes -------------------------------------------------------------------------------


def normalize_country_code(value: str) -> str:
    code = value.strip().upper()
    if not re.fullmatch(r"[A-Z]{2}", code) or pycountry.countries.get(alpha_2=code) is None:
        raise ValueError("Country must be an ISO 3166-1 alpha-2 code, e.g. IN")
    return code


def normalize_language_code(value: str) -> str:
    """ISO 639-1 language with optional ISO 3166-1 region: 'en', 'hi', 'en-IN'."""
    raw = value.strip().replace("_", "-")
    lang, _, region = raw.partition("-")
    lang = lang.lower()
    if not re.fullmatch(r"[a-z]{2}", lang) or pycountry.languages.get(alpha_2=lang) is None:
        raise ValueError("Language must be an ISO 639-1 code such as 'en', optionally with a region ('en-IN')")
    if not region:
        return lang
    return f"{lang}-{normalize_country_code(region)}"
