"""Article processing settings (environment only; independent of the web app's settings)."""

from functools import lru_cache

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

# Embedding models are no longer configured here (Phase 8): the processor loads the model of the ACTIVE row
# of `embedding_versions` (see app/embeddings/versions.py and `python -m app.embeddings`).
DEFAULT_SPACY_MODEL = "en_core_web_sm"  # 3.8.0, MIT; installed as a pinned wheel


class ProcessingSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=None, extra="ignore", case_sensitive=False)

    database_url: str

    # Models
    embedding_batch_size: int = Field(default=32, ge=1, le=512)
    embedding_device: str = Field(default="cpu", pattern=r"^(cpu|cuda(:\d+)?|mps)$")
    spacy_model: str = Field(default=DEFAULT_SPACY_MODEL, min_length=2, max_length=100)

    # Queue
    processing_batch_size: int = Field(default=32, ge=1, le=1000)
    processing_interval_seconds: int = Field(default=300, ge=5, le=86_400)
    processing_max_attempts: int = Field(default=3, ge=1, le=20)
    processing_retry_backoff_seconds: int = Field(default=300, ge=0, le=86_400)  # x 2^(attempts-1)
    processing_stale_after_seconds: int = Field(default=1800, ge=0, le=86_400)
    processing_startup_timeout_seconds: int = Field(default=300, ge=1, le=3600)

    # Duplicate detection. Similarity thresholds belong to the active embedding version (calibrated per
    # model); these optional env values override it (emergency use only, they are model-specific).
    duplicate_window_hours: float = Field(default=72, gt=0, le=24 * 365)
    duplicate_similarity_threshold: float | None = Field(default=None, gt=0, le=1)
    duplicate_min_title_words: int = Field(default=4, ge=1, le=50)

    # Event candidate grouping (experimental thresholds: calibrate on real data)
    event_window_hours: float = Field(default=72, gt=0, le=24 * 365)
    event_similarity_threshold: float | None = Field(default=None, gt=0, le=1)

    # Query-embedding endpoint for search (internal Compose network only; see app/embeddings/server.py)
    query_embedding_port: int = Field(default=8001, ge=0, le=65535)  # 0 disables it
    query_embedding_concurrency: int = Field(default=2, ge=1, le=16)
    # Brand and niche embeddings of the active version are refreshed (missing/stale only) every cycle.
    refresh_entity_embeddings: bool = True


@lru_cache
def get_processing_settings() -> ProcessingSettings:
    return ProcessingSettings()  # type: ignore[call-arg]
