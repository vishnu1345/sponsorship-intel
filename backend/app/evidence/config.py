"""Evidence layer settings (environment only; no secrets). Defaults are conservative: the news mirror is on (it only
copies data already stored), external source adapters are OFF until explicitly enabled."""

from functools import lru_cache

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class EvidenceSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=None, extra="ignore", case_sensitive=False)

    database_url: str = ""
    # Mirror stored articles / article signals into the unified evidence model (idempotent, bounded per cycle).
    evidence_mirror_enabled: bool = True
    evidence_mirror_batch: int = Field(default=300, ge=1, le=5000)
    # Master switch for source adapters (MS1 ships none that touch external sources).
    evidence_adapters_enabled: bool = False
    # Comma-separated adapter keys that stay disabled even when the master switch is on.
    evidence_disabled_adapters: str = ""
    # Near-duplicate (syndicated copy) detection: max Hamming distance between 64-bit simhashes (0 = exact only).
    evidence_near_duplicate_distance: int = Field(default=6, ge=0, le=12)
    # Signals are considered fresh/recent inside these windows (days since the best-known date).
    evidence_fresh_days: int = Field(default=14, ge=1, le=365)
    evidence_recent_days: int = Field(default=60, ge=1, le=730)
    adapter_lease_seconds: int = Field(default=900, ge=30, le=86_400)

    @field_validator("evidence_disabled_adapters")
    @classmethod
    def _clean(cls, value: str) -> str:
        return ",".join(k for k in (p.strip().lower() for p in value.split(",")) if k)

    @property
    def disabled_adapters(self) -> frozenset[str]:
        return frozenset(k for k in self.evidence_disabled_adapters.split(",") if k)


@lru_cache
def get_evidence_settings() -> EvidenceSettings:
    return EvidenceSettings()
