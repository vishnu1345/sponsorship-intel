from urllib.parse import parse_qsl, unquote, urljoin, urlsplit
import re

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy import select

from app.evidence.resolution import resolve_brand
from app.models import Brand
from app.normalization import canonical_domain, normalize_url
from app.recruitment.adapter import allowed_page

KEY = "official_website_monitor"
KINDS = ("home", "sitemap", "product", "collection", "campaign", "partnership")
_BLOCKED = re.compile(r"(?:^|/)(?:account|cart|checkout|login|log-in|signin|sign-in|register|search|orders?|admin|api|password|wishlist|tracking|track-order|session|token|oauth|auth|reset|recover|logout|payment|private)(?:/|$)", re.I)
_TRACK = re.compile(r"^(?:utm_\w+|gclid|fbclid|msclkid|ref|source|_pos|_sid|_ss)$", re.I)


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=None, extra="ignore")
    monitor_domains: str = ""  # exact reviewed brand hosts; empty = no access
    monitor_seeds: str = ""  # optional reviewed exact initial URLs; defaults to official homepage
    monitor_path_grants: dict[str, list[str]] = {}  # optional allowed path prefixes per domain
    monitor_fetches: int = Field(60, ge=1, le=250)
    monitor_daily_fetches: int = Field(250, ge=1, le=1000)
    monitor_domains_per_run: int = Field(12, ge=1, le=20)
    monitor_domain_fetches: int = Field(12, ge=2, le=50)
    monitor_pages_per_domain: int = Field(40, ge=2, le=100)
    monitor_runtime_seconds: int = Field(600, ge=20, le=1800)
    monitor_interval_seconds: int = Field(1800, ge=60, le=86400)
    monitor_page_hours: int = Field(24, ge=1, le=168)
    monitor_partnership_hours: int = Field(6, ge=1, le=168)
    monitor_gemini_calls: int = Field(0, ge=0, le=3)

    @field_validator("monitor_domains")
    @classmethod
    def validate_domains(cls, value):
        hosts = set(filter(None, (h.strip().lower() for h in value.split(","))))
        if len(hosts) > 100:
            raise ValueError("at most 100 reviewed domains")
        for host in hosts:
            if not re.fullmatch(r"(?:[a-z0-9-]+\.)+[a-z]{2,}", host) or host.startswith("www.") or not allowed_page("https://" + host):
                raise ValueError("expected reviewed exact public domain names without www")
        return value.lower()

    @field_validator("monitor_path_grants")
    @classmethod
    def validate_paths(cls, value):
        if any(not paths or any(not p.startswith("/") or "?" in p or "#" in p or ".." in p for p in paths) for paths in value.values()):
            raise ValueError("path grants must be nonempty absolute path prefixes")
        return value

    def permits(self, url, domain):
        normalized = monitor_url(url, domain)
        if not normalized or domain not in self.domains:
            return False
        path = urlsplit(normalized).path
        return path == "/robots.txt" or domain not in self.monitor_path_grants or any(
            path == prefix.rstrip("/") or path.startswith(prefix.rstrip("/") + "/") for prefix in self.monitor_path_grants[domain])

    @property
    def seeds(self):
        return [u.strip() for u in self.monitor_seeds.split(",") if u.strip()]

    @property
    def domains(self):
        return sorted(set(h.strip() for h in self.monitor_domains.split(",") if h.strip()))


def monitor_url(value, domain, base=""):
    """Allow only an exact verified host (including its www form), HTTPS, and queryless public content."""
    try:
        raw = urljoin(base, value)
        parts = urlsplit(raw)
        if parts.scheme != "https" or parts.port not in (None, 443) or not allowed_page(raw):
            return None
        query = parse_qsl(parts.query, keep_blank_values=True)
        sitemap_query = bool(query and "sitemap" in parts.path.lower() and all(k in ("from", "to", "page") and v.isdigit() and len(v) <= 20 for k, v in query))
        if parts.query and not sitemap_query and not all(_TRACK.fullmatch(k) for k, _ in query):
            return None
        if re.search(r"\.(?:pdf|zip|gz|png|jpe?g|webp|gif|svg|ico|mp[34]|wav|css|js|json|woff2?|ttf)(?:$|/)", parts.path, re.I):
            return None
        if _BLOCKED.search(unquote(parts.path)) or "\\" in unquote(parts.path) or ";" in unquote(parts.path) or re.search(r"%(?:2f|5c|25|2e|00|0a|0d)", parts.path, re.I) or len(raw) > 600:
            return None
        url = normalize_url(parts._replace(query=parts.query if sitemap_query else "", fragment="").geturl())
        if canonical_domain(url) != domain:
            return None
        return url.rstrip("/") if urlsplit(url).path != "/" else url
    except (ValueError, TypeError):
        return None


def url_key(url):
    parts = urlsplit(url)
    return "https://" + canonical_domain(url) + (parts.path.rstrip("/") or "/") + ("?" + parts.query if parts.query else "")


def kind_for(url):
    path = urlsplit(url).path.casefold()
    if path.endswith(".xml") or "sitemap" in path:
        return "sitemap"
    if re.search(r"(?:affiliate|ambassador|influencer|creator|collab|partner|application)", path):
        return "partnership"
    if re.search(r"/(?:products?|product-detail|p)/", path):
        return "product"
    if re.search(r"/(?:collections?|category|catalog|shop|all-products|products?)(?:/|$)", path):
        return "collection"
    if re.search(r"(?:campaign|announcement|press|news|launch|media-kit|blogs?)/?", path):
        return "campaign"
    return "home" if path == "/" else None


def verified_brands(s, settings):
    """A grant is necessary but the registry must independently resolve the exact official site."""
    result = {}
    for brand in s.scalars(select(Brand).where(Brand.is_active, Brand.merged_into_id.is_(None),
            Brand.verification_state.in_(("curated", "website_verified")), Brand.canonical_domain.in_(settings.domains))):
        domain = brand.canonical_domain
        if (brand.website and monitor_url(brand.website, domain) and
                resolve_brand(s, brand.name, domain=domain).brand_id == brand.id):
            result[domain] = brand
    return result
