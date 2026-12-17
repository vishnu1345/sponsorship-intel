"""Article processing settings (environment only; independent of the web app's settings)."""

from functools import lru_cache

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

DEFAULT_EMBEDDING_MODEL = "sentence-transformers/all-MiniLM-L6-v2"
# Hugging Face commit of the model repository (pinned: weights, tokenizer and config never change
# underneath us). License: Apache-2.0.
DEFAULT_EMBEDDING_MODEL_REVISION = "1110a243fdf4706b3f48f1d95db1a4f5529b4d41"
DEFAULT_SPACY_MODEL = "en_core_web_sm"  # 3.8.0, MIT; installed as a pinned wheel


class ProcessingSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=None, extra="ignore", case_sensitive=False)

    database_url: str

    # Models
    embedding_model: str = Field(default=DEFAULT_EMBEDDING_MODEL, min_length=3, max_length=200)
    embedding_model_revision: str = Field(default=DEFAULT_EMBEDDING_MODEL_REVISION, min_length=1, max_length=100)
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

    # Duplicate detection (experimental thresholds: calibrate on real data)
    duplicate_window_hours: float = Field(default=72, gt=0, le=24 * 365)
    duplicate_similarity_threshold: float = Field(default=0.95, gt=0, le=1)
    duplicate_min_title_words: int = Field(default=4, ge=1, le=50)

    # Event candidate grouping (experimental thresholds: calibrate on real data)
    event_window_hours: float = Field(default=72, gt=0, le=24 * 365)
    event_similarity_threshold: float = Field(default=0.75, gt=0, le=1)


@lru_cache
def get_processing_settings() -> ProcessingSettings:
    return ProcessingSettings()  # type: ignore[call-arg]
