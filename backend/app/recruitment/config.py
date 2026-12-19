"""Recruitment discovery settings (environment only). Defaults are deliberately small: the adapter is also disabled in
`adapter_state` until an operator enables it, and EVIDENCE_ADAPTERS_ENABLED must be on."""

from functools import lru_cache

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.taxonomy import CATEGORY_IDS


class RecruitmentSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=None, extra="ignore", case_sensitive=False)

    database_url: str = ""
    # --- planning / search budgets (hard, per run) ---
    recruitment_categories: str = ""                       # comma list of category ids; empty = demand-driven + cold-start list
    recruitment_geographies: str = "India"
    recruitment_searches_per_run: int = Field(default=6, ge=0, le=50)
    recruitment_results_per_search: int = Field(default=8, ge=1, le=20)
    recruitment_fetches_per_run: int = Field(default=20, ge=0, le=200)
    recruitment_query_cooldown_hours: float = Field(default=72, ge=0, le=24 * 60)
    recruitment_page_recheck_days: int = Field(default=14, ge=1, le=365)   # a URL fetched sooner is not fetched again
    recruitment_max_runtime_seconds: int = Field(default=900, ge=30, le=7200)
    recruitment_max_page_bytes: int = Field(default=1_500_000, ge=50_000, le=5_000_000)
    recruitment_demand_min_count: int = Field(default=3, ge=1, le=1000)    # k-anonymity for demand aggregates
    # --- revalidation ---
    recruitment_revalidate_per_run: int = Field(default=5, ge=0, le=50)
    recruitment_campaign_revalidate_days: int = Field(default=3, ge=1, le=60)
    recruitment_evergreen_revalidate_days: int = Field(default=14, ge=1, le=180)
    recruitment_ambiguous_revalidate_days: int = Field(default=7, ge=1, le=90)
    recruitment_withdraw_after_failures: int = Field(default=2, ge=1, le=10)
    # --- inference: off | gemini (free tier, public pages only, metered purpose 'recruitment') ---
    recruitment_llm_provider: str = Field(default="off", pattern=r"^(off|gemini)$")
    recruitment_llm_max_calls_per_run: int = Field(default=5, ge=0, le=50)
    recruitment_llm_daily_cap: int = Field(default=20, ge=0, le=500)
    # --- scheduled worker ---
    recruitment_interval_seconds: float = Field(default=21_600, ge=60, le=7 * 86_400)
    # --- search provider (same variables as brand discovery / research) ---
    search_provider: str = Field(default="disabled", pattern=r"^(disabled|searxng)$")
    searxng_base_url: str | None = Field(default=None, max_length=200)
    search_timeout_seconds: float = Field(default=15, gt=0, le=120)
    search_max_attempts: int = Field(default=2, ge=1, le=5)
    search_min_interval_seconds: float = Field(default=2.0, ge=0, le=60)
    search_cache_ttl_hours: float = Field(default=24, ge=0, le=24 * 30)

    @field_validator("recruitment_categories")
    @classmethod
    def _cats(cls, v: str) -> str:
        items = [c.strip().lower() for c in v.split(",") if c.strip()]
        bad = [c for c in items if c not in CATEGORY_IDS]
        if bad:
            raise ValueError(f"unknown categories: {bad}")
        return ",".join(items)

    @property
    def categories(self) -> list[str]:
        return [c for c in self.recruitment_categories.split(",") if c]

    @property
    def geographies(self) -> list[str]:
        return [g.strip() for g in self.recruitment_geographies.split(",") if g.strip()] or ["India"]


@lru_cache
def get_recruitment_settings() -> RecruitmentSettings:
    return RecruitmentSettings()
