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

    # --- Temporary internal admin API key (X-Admin-API-Key). Unset = admin API disabled. ---
    admin_api_key: SecretStr | None = None

    @field_validator("trusted_origins", mode="before")
    @classmethod
    def _split_origins(cls, value: object) -> object:
        if isinstance(value, str):
            return [o.strip().rstrip("/") for o in value.split(",") if o.strip()]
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
