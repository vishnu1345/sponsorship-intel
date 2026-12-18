"""Matching worker settings (environment only)."""

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class MatchingSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=None, extra="ignore", case_sensitive=False)

    database_url: str
    # Creator/event embeddings come from the article-processor (/embed-documents). Empty: no embeddings are
    # generated, semantic relevance is recorded as a missing feature.
    query_embedding_url: str = Field(default="", max_length=200)
    matching_embedding_timeout_seconds: float = Field(default=60.0, gt=0, le=600)
    matching_interval_seconds: int = Field(default=86_400, ge=60, le=7 * 86_400)
    matching_startup_timeout_seconds: int = Field(default=300, ge=1, le=3600)
    # Phase 15D: event-driven creator matching (requests written by onboarding / profile edits)
    matching_request_batch: int = Field(default=20, ge=1, le=500)
    matching_request_max_attempts: int = Field(default=3, ge=1, le=10)
    matching_request_lease_seconds: int = Field(default=600, ge=30, le=86_400)
    matching_request_retry_seconds: int = Field(default=60, ge=1, le=86_400)
