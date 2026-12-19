"""Positive publisher and path grants. No network/API account is assumed to be approved."""
import re
from urllib.parse import urlsplit

from pydantic import BaseModel, Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.monitor.policy import monitor_url, url_key
from app.recruitment.adapter import allowed_page

KEY = "public_partnerships"
KINDS = {"brand": "brand_website", "agency": "agency_page", "network": "agency_page"}


class Grant(BaseModel):
    name: str = Field(min_length=2, max_length=100)
    kind: str
    paths: list[str] = Field(min_length=1, max_length=30)
    seeds: list[str] = Field(default_factory=list, max_length=30)

    @field_validator("kind")
    @classmethod
    def valid_kind(cls, value):
        if value not in KINDS:
            raise ValueError("expected brand, agency or network")
        return value

    @field_validator("paths")
    @classmethod
    def valid_paths(cls, values):
        if any(not v.startswith("/") or v == "/" or any(x in v for x in ("?", "#", "..", "\\")) for v in values):
            raise ValueError("reviewed, non-root public path prefixes required")
        return values


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=None, extra="ignore")
    partnership_sources: dict[str, Grant] = Field(default_factory=dict)
    partnership_fetches: int = Field(24, ge=1, le=100)
    partnership_daily_fetches: int = Field(120, ge=1, le=500)
    partnership_domain_fetches: int = Field(8, ge=2, le=30)
    partnership_searches: int = Field(2, ge=0, le=6)
    partnership_runtime_seconds: int = Field(240, ge=20, le=900)
    partnership_interval_seconds: int = Field(21600, ge=300, le=604800)
    partnership_gemini_calls: int = Field(0, ge=0, le=3)
    partnership_recheck_days: int = Field(14, ge=1, le=60)

    @field_validator("partnership_sources")
    @classmethod
    def valid_sources(cls, grants):
        if len(grants) > 50:
            raise ValueError("maximum 50 reviewed publishers")
        for host, grant in grants.items():
            if (not re.fullmatch(r"(?:[a-z0-9-]+\.)+[a-z]{2,}", host) or host.startswith("www.")
                    or not allowed_page("https://" + host) or host.endswith(("googlevideo.com", "youtube-nocookie.com", "ytimg.com"))):
                raise ValueError("expected exact reviewed publisher host")
            if any(not permitted_url(url, host, grant) for url in grant.seeds):
                raise ValueError("seed outside reviewed path scope")
        return grants

    def grant(self, url):
        try:
            host = (urlsplit(url).hostname or "").removeprefix("www.")
        except (TypeError, ValueError):
            return None
        grant = self.partnership_sources.get(host)
        return grant if grant and permitted_url(url, host, grant) else None


def permitted_url(url, host, grant):
    normalized = monitor_url(url, host)
    if not normalized or urlsplit(url).query:
        return None
    path = urlsplit(normalized).path
    if any(part in (".", "..") for part in path.split("/")) or "//" in path:
        return None
    if path == "/robots.txt" or any(path == p.rstrip("/") or path.startswith(p.rstrip("/") + "/") for p in grant.paths):
        return normalized
    return None


def host_for(url):
    return (urlsplit(url).hostname or "").removeprefix("www.")


def page_key(url):
    return url_key(url)
