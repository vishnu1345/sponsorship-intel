"""Positive source grants. An API project approval is not a grant for graph derivation."""
from datetime import timedelta
from urllib.parse import urlsplit

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.recruitment.adapter import allowed_page

KEY = "reverse_public_web"
KINDS = {"brand": "brand_website", "agency": "agency_page", "portfolio": "creator_report", "news": "news_article"}
MAX_AGE = timedelta(days=730)
RECHECK = timedelta(days=90)
WEIGHTS = {"taxonomy": .45, "audience": .20, "platform": .15, "embedding": .15, "geography": .05}


class Settings(BaseSettings):
    model_config = SettingsConfigDict(extra="ignore", env_file=None)
    reverse_sources: str = ""  # reviewed exact host=kind pairs, including permission for this use
    reverse_gemini_calls: int = Field(default=0, ge=0, le=3)  # opt-in to sharing public follow-up quotes
    reverse_interval_seconds: int = Field(default=21600, ge=300, le=604800)
    reverse_searches: int = Field(default=2, ge=0, le=8)
    reverse_fetches: int = Field(default=8, ge=1, le=40)
    reverse_similarity_weights: dict[str, float] = WEIGHTS
    reverse_pool: int = Field(default=100, ge=1, le=250)
    reverse_min_similarity: float = Field(default=0.58, ge=0.1, le=1)
    reverse_runtime_seconds: int = Field(default=120, ge=15, le=600)

    @field_validator("reverse_similarity_weights")
    @classmethod
    def valid_weights(cls, value):
        if set(value) != set(WEIGHTS) or not all(0 <= w <= 1 for w in value.values()) or abs(sum(value.values())-1) > 1e-8:
            raise ValueError("provide all five feature weights, nonnegative and summing to one")
        return value

    @field_validator("reverse_sources")
    @classmethod
    def valid_sources(cls, value):
        import re
        seen = set()
        for pair in filter(None, value.lower().split(",")):
            host, _, kind = pair.strip().partition("=")
            if (kind not in KINDS or not re.fullmatch(r"(?:[a-z0-9-]+\.)+[a-z]{2,}", host)
                    or host.startswith("www.") or host in seen or not allowed_page("https://" + host)
                    or host.endswith(("youtube-nocookie.com", "googlevideo.com", "ytimg.com"))):
                raise ValueError("expected a unique public publisher host=brand|agency|portfolio|news")
            seen.add(host)
        return value.lower()

    @property
    def grants(self):
        return dict(pair.strip().split("=") for pair in self.reverse_sources.split(",") if pair.strip())

    def kind(self, url):
        if not url or not allowed_page(url):
            return None
        return self.grants.get((urlsplit(url).hostname or "").removeprefix("www."))


def permitted(ev, st, now):
    kind = st.kind(ev.canonical_url)
    if not kind or ev.origin_evidence_id or ev.provenance.get("ms4_copy"):
        return False
    if ev.verification_status not in ("verified", "unverified") or not (
            now - RECHECK < ev.last_observed_at <= now):
        return False
    if ev.published_at and not now - MAX_AGE < ev.published_at <= now:
        return False
    if ev.adapter_key == "news_rss":
        return (kind == "news" and ev.article_id is not None and ev.source_id is not None
                and ev.source_type in ("news_article", "press_release"))
    return (ev.adapter_key == KEY and ev.provenance.get("access") == "direct_public_page"
            and ev.source_type == KINDS[kind])
