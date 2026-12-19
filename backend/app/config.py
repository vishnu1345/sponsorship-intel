"""Application settings, loaded from environment variables (never hardcoded)."""

from functools import lru_cache
from typing import Literal

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict
from typing_extensions import Annotated

_PLACEHOLDER_SECRETS = {"", "change-me", "changeme", "secret", "replace-me"}


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=None, extra="ignore", case_sensitive=False)

    environment: Literal["development", "test", "production"] = "development"

    database_url: str

    # --- JWT -----------------------------------------------------------------
    jwt_secret: str = Field(min_length=32, repr=False)
    jwt_algorithm: Literal["HS256", "HS384", "HS512"] = "HS256"
    jwt_issuer: str = "sponsorship-intel"
    jwt_audience: str = "sponsorship-intel-web"
    jwt_expire_minutes: int = Field(default=1440, gt=0)

    # --- Cookies -------------------------------------------------------------
    auth_cookie_name: str = "si_access"
    csrf_cookie_name: str = "si_csrf"
    csrf_header_name: str = "X-CSRF-Token"
    # Secure by default. Only explicit local HTTP development may set this to false.
    auth_cookie_secure: bool = True

    # --- CSRF trusted origins (comma-separated in the environment) --------------
    trusted_origins: Annotated[list[str], NoDecode] = Field(default_factory=list)

    # --- Rate limiting (per client IP, per auth endpoint; 0 disables) ------------
    auth_rate_limit_max: int = Field(default=10, ge=0)
    auth_rate_limit_window_seconds: int = Field(default=60, gt=0)
    # Only trust X-Forwarded-For when the backend is reachable solely via a trusted proxy.
    trust_proxy_headers: bool = False

    # --- Search (Phase 8) -----------------------------------------------------------------
    # Query embeddings come from the article-processor's internal endpoint (empty: keyword search only).
    query_embedding_url: str = Field(default="", max_length=200)
    query_embedding_timeout_seconds: float = Field(default=3.0, gt=0, le=30)
    query_embedding_concurrency: int = Field(default=4, ge=1, le=32)  # per API process
    search_rate_limit_max: int = Field(default=60, ge=0)  # per user per window; 0 disables
    search_rate_limit_window_seconds: int = Field(default=60, gt=0)
    leads_rate_limit_max: int = Field(default=120, ge=0)  # per creator per window (lead reads + feedback); 0 disables
    leads_rate_limit_window_seconds: int = Field(default=60, gt=0)
    contacts_rate_limit_max: int = Field(default=30, ge=0)  # brand-contact reads per creator per window; 0 disables
    contacts_rate_limit_window_seconds: int = Field(default=60, gt=0)
    notifications_rate_limit_max: int = Field(default=120, ge=0)  # per user per window (Phase 11); 0 disables
    notifications_rate_limit_window_seconds: int = Field(default=60, gt=0)
    # --- Pitch drafting (Phase 12): local inference only (Ollama); `disabled` always uses the template ---------------
    # Private creator data: local model or templates only. Hosted providers (gemini) are deliberately not allowed.
    pitch_llm_provider: Literal["ollama", "disabled"] = "ollama"
    ollama_base_url: str = Field(default="http://ollama:11434", max_length=200)
    ollama_model: str = Field(default="qwen3:1.7b", min_length=1, max_length=100)
    ollama_num_ctx: int = Field(default=8192, ge=2048, le=131072)
    pitch_llm_timeout_seconds: float = Field(default=90.0, gt=0, le=600)  # TOTAL budget across attempts
    pitch_llm_max_attempts: int = Field(default=2, ge=1, le=4)  # transient errors and invalid outputs
    # Grammar-constrained decoding (Ollama `format` = JSON schema) stalled/timed out on small CPU-only hosts; off by
    # default: the prompt asks for JSON and Pydantic validates it either way.
    pitch_constrained_output: bool = False
    pitch_max_output_tokens: int = Field(default=500, ge=100, le=4000)
    pitch_max_concurrent: int = Field(default=2, ge=1, le=16)  # generations in flight per API process
    pitch_stale_seconds: int = Field(default=180, ge=10, le=3600)  # a 'generating' row older than this is abandoned
    pitch_rate_limit_max: int = Field(default=10, ge=0)  # generations per user per window; 0 disables
    pitch_rate_limit_window_seconds: int = Field(default=600, gt=0)
    contact_freshness_days: int = Field(default=90, ge=1, le=3650)  # source_verified older than this -> stale
    search_candidate_pool: int = Field(default=50, ge=5, le=200)
    search_rrf_k: int = Field(default=60, ge=1, le=1000)
    search_hnsw_ef_search: int = Field(default=64, ge=10, le=1000)
    search_statement_timeout_ms: int = Field(default=5000, ge=100, le=60000)

    # --- Temporary internal admin API key (X-Admin-API-Key). Unset = admin API disabled. ---
    admin_api_key: SecretStr | None = None

    # --- Private pilot: when set, only these addresses may sign up or log in (comma-separated). Empty = open. ---
    pilot_allowed_emails: Annotated[frozenset[str], NoDecode] = Field(default_factory=frozenset)

    @field_validator("trusted_origins", mode="before")
    @classmethod
    def _split_origins(cls, value: object) -> object:
        if isinstance(value, str):
            return [o.strip().rstrip("/") for o in value.split(",") if o.strip()]
        return value

    @field_validator("pilot_allowed_emails", mode="before")
    @classmethod
    def _split_pilot_emails(cls, value: object) -> object:
        if isinstance(value, str):
            return frozenset(e.strip().lower() for e in value.split(",") if e.strip())
        return value

    @field_validator("jwt_secret")
    @classmethod
    def _reject_placeholder_secret(cls, value: str) -> str:
        if value.strip().lower() in _PLACEHOLDER_SECRETS:
            raise ValueError("JWT_SECRET must be a random value (see .env.example)")
        return value

    @field_validator("admin_api_key", mode="before")
    @classmethod
    def _empty_admin_key_is_unset(cls, value: object) -> object:
        return None if isinstance(value, str) and not value.strip() else value

    @field_validator("admin_api_key")
    @classmethod
    def _strong_admin_key(cls, value: SecretStr | None) -> SecretStr | None:
        if value is None:
            return None
        raw = value.get_secret_value()
        if len(raw) < 32 or raw.strip().lower() in _PLACEHOLDER_SECRETS or raw.startswith("change-me"):
            raise ValueError("ADMIN_API_KEY must be a random value of at least 32 characters (see .env.example)")
        return value

    @model_validator(mode="after")
    def _production_guards(self) -> "Settings":
        if self.environment == "production":
            if not self.auth_cookie_secure:
                raise ValueError("AUTH_COOKIE_SECURE must be true in production")
            if not self.trusted_origins:
                raise ValueError("TRUSTED_ORIGINS must be set in production")
        return self


@lru_cache
def get_settings() -> Settings:
    return Settings()  # type: ignore[call-arg]
