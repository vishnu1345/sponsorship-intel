"""Digest worker / email settings (environment only). Defaults send NOTHING externally: EMAIL_PROVIDER=console."""

from typing import Literal

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict
from typing_extensions import Annotated

DEFAULT_TIMEZONE = "Asia/Kolkata"
DEFAULT_HOUR = 9
DEFAULT_WEEKDAY = 0  # Monday


class DigestSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=None, extra="ignore", case_sensitive=False)

    database_url: str
    jwt_secret: str = Field(min_length=32, repr=False)  # signs unsubscribe tokens (scoped, distinct audience)
    app_base_url: str = Field(default="http://localhost:3000", max_length=200)  # origin used in email links

    # Selection (never per-user in this phase)
    digest_min_score: float = Field(default=60.0, ge=0, le=100)
    digest_max_leads: int = Field(default=5, ge=1, le=10)

    # Worker
    digest_poll_interval_seconds: int = Field(default=60, ge=5, le=3600)
    digest_generation_batch: int = Field(default=50, ge=1, le=500)
    digest_dispatch_batch: int = Field(default=20, ge=1, le=200)
    digest_max_attempts: int = Field(default=3, ge=1, le=10)
    digest_retry_backoff_seconds: int = Field(default=300, ge=1, le=86_400)  # x 2^(attempt-1)
    digest_stale_after_seconds: int = Field(default=600, ge=30, le=86_400)
    digest_startup_timeout_seconds: int = Field(default=300, ge=1, le=3600)

    # Email provider
    email_provider: Literal["console", "smtp"] = "console"
    email_from_address: str = Field(default="digest@sponsorship-intel.invalid", max_length=200)
    email_from_name: str = Field(default="Sponsorship Intel", max_length=80)
    smtp_host: str = Field(default="", max_length=200)
    smtp_port: int = Field(default=1025, ge=1, le=65535)
    smtp_username: str = Field(default="", max_length=200)
    smtp_password: SecretStr | None = None
    smtp_starttls: bool = False
    smtp_use_ssl: bool = False
    smtp_timeout_seconds: float = Field(default=15.0, gt=0, le=120)

    # Private pilot. PILOT_ALLOWED_EMAILS (shared with the backend) also restricts email RECIPIENTS: when set,
    # mail to any other address is cancelled (recipient_not_allowed). Synthetic accounts are never emailed.
    pilot_allowed_emails: Annotated[frozenset[str], NoDecode] = Field(default_factory=frozenset)
    # Pilot-only daily status email when nothing new qualifies (says so; never repeats or invents opportunities).
    digest_empty_status_email: bool = False

    @field_validator("pilot_allowed_emails", mode="before")
    @classmethod
    def _split_pilot_emails(cls, value: object) -> object:
        if isinstance(value, str):
            return frozenset(e.strip().lower() for e in value.split(",") if e.strip())
        return value

    @field_validator("app_base_url")
    @classmethod
    def _origin(cls, v: str) -> str:
        v = v.strip().rstrip("/")
        if not v.startswith(("http://", "https://")) or any(c in v for c in " \r\n\"'<>"):
            raise ValueError("APP_BASE_URL must be an http(s) origin")
        return v

    @field_validator("email_from_address", "email_from_name")
    @classmethod
    def _no_header_injection(cls, v: str) -> str:
        if any(c in v for c in "\r\n<>"):
            raise ValueError("must not contain line breaks or angle brackets")
        return v.strip()

    @model_validator(mode="after")
    def _smtp_complete(self) -> "DigestSettings":
        if self.email_provider == "smtp" and not self.smtp_host:
            raise ValueError("SMTP_HOST is required when EMAIL_PROVIDER=smtp")
        if self.smtp_starttls and self.smtp_use_ssl:
            raise ValueError("SMTP_STARTTLS and SMTP_USE_SSL are mutually exclusive")
        return self
