"""Brand discovery settings (environment only). Thresholds form the versioned acceptance policy (rules.Policy)."""

from functools import lru_cache

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.brand_discovery.rules import Policy

DEFAULT_USER_AGENT = ("SponsorshipIntelBrandVerifier/0.15 (+verifies official brand websites found via search; "
                      "one homepage request per brand; respects robots.txt)")


class BrandDiscoverySettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=None, extra="ignore", case_sensitive=False)

    database_url: str
    brand_discovery_enabled: bool = True

    # Acceptance policy (versioned: any change re-evaluates unresolved candidates)
    brand_discovery_min_register_score: int = Field(default=4, ge=1, le=20)
    brand_discovery_min_score_short_names: int = Field(default=5, ge=1, le=20)
    brand_discovery_group_prefix_min_orgs: int = Field(default=2, ge=1, le=20)

    # Bounded work per cycle
    brand_discovery_ingest_batch: int = Field(default=2000, ge=1, le=100_000)
    brand_discovery_evaluate_batch: int = Field(default=200, ge=1, le=10_000)
    brand_discovery_relink_batch: int = Field(default=200, ge=1, le=10_000)  # articles per cycle
    brand_discovery_max_attempts: int = Field(default=5, ge=1, le=50)
    brand_discovery_retry_backoff_seconds: int = Field(default=300, ge=0, le=86_400)  # x 2^(attempts-1)

    # Enrichment: deterministic rules first; local LLM only for unresolved industry, bounded per cycle.
    # off | ollama (local) | gemini (hosted free tier; brand name + public news excerpts only; metered)
    brand_enrichment_llm_provider: str = Field(default="off", pattern=r"^(off|ollama|gemini)$")
    brand_enrichment_llm_max_calls: int = Field(default=3, ge=0, le=100)
    brand_enrichment_llm_timeout_seconds: float = Field(default=90, gt=0, le=900)
    brand_enrichment_max_attempts: int = Field(default=3, ge=1, le=20)
    ollama_base_url: str = Field(default="http://ollama:11434", max_length=200)
    ollama_model: str = Field(default="qwen3:1.7b", min_length=1, max_length=100)
    brand_enrichment_num_ctx: int = Field(default=2048, ge=1024, le=32768)

    # Website verification: search results are leads only; a site counts only after an SSRF-safe homepage fetch
    search_provider: str = Field(default="disabled", pattern=r"^(disabled|searxng)$")
    searxng_base_url: str | None = Field(default=None, max_length=200)
    search_timeout_seconds: float = Field(default=15, gt=0, le=120)
    brand_website_checks_per_cycle: int = Field(default=5, ge=0, le=100)
    brand_verifier_user_agent: str = Field(default=DEFAULT_USER_AGENT, min_length=8, max_length=256)
    brand_verifier_max_bytes: int = Field(default=1_000_000, ge=10_000, le=5_000_000)

    @property
    def policy(self) -> Policy:
        return Policy(min_register_score=self.brand_discovery_min_register_score,
                      min_score_short_or_lowercase=self.brand_discovery_min_score_short_names,
                      group_prefix_min_orgs=self.brand_discovery_group_prefix_min_orgs)


@lru_cache
def get_brand_discovery_settings() -> BrandDiscoverySettings:
    return BrandDiscoverySettings()  # type: ignore[call-arg]
