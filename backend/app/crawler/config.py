"""Crawler settings (environment only). Separate from app.config.Settings so the worker does
not need web secrets such as JWT_SECRET."""

import re
from functools import lru_cache

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

DEFAULT_USER_AGENT = "SponsorshipIntelRSS/0.5 (+feed reader; polls public RSS/Atom feeds; respects robots.txt)"


class CrawlerSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=None, extra="ignore", case_sensitive=False)

    database_url: str

    # Scheduling
    rss_crawl_interval_seconds: int = Field(default=1800, ge=60, le=86_400)
    # A source is not re-fetched sooner than this (doubles per consecutive failure, max 6 h).
    rss_min_source_interval_seconds: int = Field(default=900, ge=0, le=86_400)
    rss_per_host_delay_seconds: float = Field(default=5.0, ge=0, le=300)

    # HTTP
    rss_connect_timeout_seconds: float = Field(default=10.0, gt=0, le=120)
    rss_request_timeout_seconds: float = Field(default=20.0, gt=0, le=300)  # read/write timeout
    rss_max_retries: int = Field(default=3, ge=0, le=10)
    rss_retry_backoff_seconds: float = Field(default=2.0, ge=0, le=60)
    rss_max_retry_after_seconds: int = Field(default=300, ge=0, le=3600)
    rss_max_response_bytes: int = Field(default=5_000_000, ge=1024, le=50_000_000)
    rss_max_redirects: int = Field(default=5, ge=0, le=10)
    rss_user_agent: str = Field(default=DEFAULT_USER_AGENT, min_length=8, max_length=256)
    rss_respect_robots_txt: bool = True

    # Processing
    rss_max_entries_per_feed: int = Field(default=500, ge=1, le=5000)

    # Worker
    rss_startup_timeout_seconds: int = Field(default=300, ge=1, le=3600)

    # Phase 15C: full-text enrichment of stored articles (public pages only; robots.txt; bounded)
    content_fetch_enabled: bool = True
    content_fetch_batch: int = Field(default=15, ge=0, le=500)
    content_max_age_days: int = Field(default=21, ge=1, le=365)
    content_max_attempts: int = Field(default=3, ge=1, le=10)
    content_retry_backoff_seconds: int = Field(default=3600, ge=0, le=7 * 86_400)
    content_max_bytes: int = Field(default=3_000_000, ge=50_000, le=20_000_000)

    @field_validator("rss_user_agent")
    @classmethod
    def _printable_ascii(cls, value: str) -> str:
        if not re.fullmatch(r"[\x20-\x7e]+", value):
            raise ValueError("RSS_USER_AGENT must be printable ASCII without line breaks")
        return value.strip()

    @property
    def total_request_seconds(self) -> float:
        """Hard per-attempt deadline (guards against slow-drip responses)."""
        return self.rss_connect_timeout_seconds + 3 * self.rss_request_timeout_seconds


@lru_cache
def get_crawler_settings() -> CrawlerSettings:
    return CrawlerSettings()  # type: ignore[call-arg]
