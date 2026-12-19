"""Builds the hosted (Gemini) provider for one purpose, metered and limited. Purposes and their switches:

    research_agent  RESEARCH_AGENT_PROVIDER=gemini   model RESEARCH_AGENT_GEMINI_MODEL or GEMINI_MODEL
    signals         SIGNALS_LLM_PROVIDER=gemini      model SIGNALS_GEMINI_MODEL or GEMINI_MODEL
    enrichment      BRAND_ENRICHMENT_LLM_PROVIDER=gemini  model BRAND_ENRICHMENT_GEMINI_MODEL or GEMINI_MODEL

Pitch drafting is deliberately absent: it uses private creator data and stays local/template (PITCH_LLM_PROVIDER
accepts only `ollama` or `disabled`). Model IDs are configuration, never code constants: check the provider's
current model list (`python -m app.agents.llm.gemini_check`) before changing them."""

from __future__ import annotations

from functools import lru_cache

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.agents.llm.usage import PURPOSES, Limits, MeteredProvider, parse_purpose_caps

_MODEL_PATTERN = r"^[a-z0-9][a-z0-9.\-]{1,79}$"


class GeminiSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=None, extra="ignore", case_sensitive=False)

    gemini_api_key: SecretStr = SecretStr("")
    gemini_model: str = Field(default="", max_length=80)
    research_agent_gemini_model: str = Field(default="", max_length=80)
    signals_gemini_model: str = Field(default="", max_length=80)
    brand_enrichment_gemini_model: str = Field(default="", max_length=80)
    gemini_base_url: str = Field(default="https://generativelanguage.googleapis.com/v1beta", max_length=200)
    gemini_timeout_seconds: float = Field(default=60, gt=0, le=600)
    gemini_thinking_level: str = Field(default="", pattern=r"^(|minimal|low|medium|high)$")
    gemini_min_output_tokens: int = Field(default=256, ge=16, le=8192)  # thinking tokens count toward the limit
    gemini_min_interval_seconds: float = Field(default=6, ge=0, le=600)  # per process; keeps under free-tier RPM
    gemini_daily_request_limit: int = Field(default=150, ge=0, le=100_000)
    gemini_daily_token_limit: int = Field(default=500_000, ge=0, le=1_000_000_000)
    gemini_purpose_daily_requests: str = Field(default="research_agent:80,signals:40,enrichment:30", max_length=200)

    @field_validator("gemini_model", "research_agent_gemini_model", "signals_gemini_model",
                     "brand_enrichment_gemini_model")
    @classmethod
    def _model_id(cls, v: str) -> str:
        import re

        v = v.strip()
        if v and not re.match(_MODEL_PATTERN, v):
            raise ValueError("invalid model id")
        return v

    @field_validator("gemini_purpose_daily_requests")
    @classmethod
    def _caps(cls, v: str) -> str:
        parse_purpose_caps(v)
        return v

    @field_validator("gemini_base_url")
    @classmethod
    def _https(cls, v: str) -> str:
        if not v.startswith("https://"):
            raise ValueError("GEMINI_BASE_URL must be https")
        return v

    def model_for(self, purpose: str) -> str:
        specific = {"research_agent": self.research_agent_gemini_model, "signals": self.signals_gemini_model,
                    "enrichment": self.brand_enrichment_gemini_model, "recruitment": "", "youtube": ""}[purpose]
        return specific or self.gemini_model

    @property
    def configured(self) -> bool:
        return bool(self.gemini_api_key.get_secret_value())

    @property
    def limits(self) -> Limits:
        return Limits(self.gemini_daily_request_limit, self.gemini_daily_token_limit,
                      parse_purpose_caps(self.gemini_purpose_daily_requests))


@lru_cache
def get_gemini_settings() -> GeminiSettings:
    return GeminiSettings()  # type: ignore[call-arg]


def build_gemini(purpose: str, *, sessions, model: str | None = None, settings: GeminiSettings | None = None,
                 client=None) -> MeteredProvider:
    """Raises app.agents.llm.LLMError when the key or model is missing (callers treat it as unavailable)."""
    from app.agents.llm.gemini import GeminiProvider

    if purpose not in PURPOSES:
        raise ValueError(f"unknown purpose {purpose!r}")
    if sessions is None:
        raise ValueError("a session factory is required: hosted usage is always metered")
    st = settings or get_gemini_settings()
    inner = GeminiProvider(st.gemini_api_key.get_secret_value(), model or st.model_for(purpose),
                           base_url=st.gemini_base_url, timeout=st.gemini_timeout_seconds,
                           thinking_level=st.gemini_thinking_level or None,
                           min_output_tokens=st.gemini_min_output_tokens,
                           min_interval_seconds=st.gemini_min_interval_seconds, client=client)
    return MeteredProvider(inner, sessions, purpose, st.limits)


def gate_name(provider) -> str:
    """Circuit-gate name for a provider instance (hosted providers get their own gate)."""
    return "gemini" if getattr(provider, "name", "") == "gemini" else "ollama"
