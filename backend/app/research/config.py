"""Research task settings (environment only)."""

from functools import lru_cache

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

DEFAULT_USER_AGENT = ("SponsorshipIntelResearch/0.15 (+reads public news pages found via search; "
                      "respects robots.txt; low request rate)")


class ResearchSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=None, extra="ignore", case_sensitive=False)

    database_url: str
    research_enabled: bool = True
    research_interval_seconds: float = Field(default=900, ge=10, le=86_400)
    research_plan_interval_seconds: float = Field(default=3600, ge=60, le=7 * 86_400)
    research_tasks_per_cycle: int = Field(default=4, ge=1, le=100)
    research_max_queued: int = Field(default=60, ge=1, le=10_000)
    research_max_attempts: int = Field(default=3, ge=1, le=20)
    research_retry_backoff_seconds: int = Field(default=1800, ge=0, le=7 * 86_400)  # x 2^(attempts-1)
    research_lease_seconds: int = Field(default=900, ge=60, le=86_400)
    research_cooldown_hours: float = Field(default=72, ge=0, le=24 * 365)  # same dedup key finished recently
    research_empty_streak_pause: int = Field(default=3, ge=1, le=100)  # consecutive empty results -> longer pause
    research_demand_min_count: int = Field(default=3, ge=1, le=1000)  # k-anonymity for demand aggregates

    # Per-task budgets (deterministic workflow)
    research_searches_per_task: int = Field(default=2, ge=0, le=10)
    research_results_per_search: int = Field(default=6, ge=1, le=20)
    research_fetches_per_task: int = Field(default=4, ge=0, le=20)
    research_max_page_bytes: int = Field(default=2_000_000, ge=10_000, le=5_000_000)
    research_max_page_age_days: int = Field(default=45, ge=1, le=3650)
    research_user_agent: str = Field(default=DEFAULT_USER_AGENT, min_length=8, max_length=256)

    # Optional local-LLM agent (the existing bounded DiscoveryAgent runtime); off by default
    research_agent_provider: str = Field(default="off", pattern=r"^(off|ollama)$")

    # Search (same provider as brand discovery; disabled = workflows that need search are skipped)
    search_provider: str = Field(default="disabled", pattern=r"^(disabled|searxng)$")
    searxng_base_url: str | None = Field(default=None, max_length=200)
    search_timeout_seconds: float = Field(default=15, gt=0, le=120)
    search_max_attempts: int = Field(default=2, ge=1, le=5)
    search_min_interval_seconds: float = Field(default=2.0, ge=0, le=60)
    search_cache_ttl_hours: float = Field(default=24, ge=0, le=24 * 30)


@lru_cache
def get_research_settings() -> ResearchSettings:
    return ResearchSettings()  # type: ignore[call-arg]
