from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(extra="ignore")
    database_url: str = ""
    youtube_api_key: SecretStr = SecretStr("")
    youtube_use_approved: bool = False
    youtube_categories: str = ""
    youtube_region: str = Field("IN", pattern=r"^[A-Z]{2}$")
    youtube_languages: str = Field("en,hi", pattern=r"^[a-z]{2}(,[a-z]{2}){0,5}$")
    youtube_recency_days: int = Field(90, ge=1, le=365)
    youtube_searches_per_run: int = Field(4, ge=0, le=20)
    youtube_daily_searches: int = Field(25, ge=0, le=100)
    youtube_daily_units: int = Field(500, ge=0, le=10000)
    youtube_units_per_run: int = Field(30, ge=1, le=100)
    youtube_channels_per_run: int = Field(4, ge=0, le=20)
    youtube_videos_per_run: int = Field(50, ge=1, le=200)
    youtube_runtime_seconds: int = Field(120, ge=10, le=600)
    youtube_interval_seconds: int = Field(21600, ge=60, le=86400)
    youtube_llm_calls: int = Field(0, ge=0, le=5)
    youtube_gemini_approved: bool = False
