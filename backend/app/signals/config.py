"""Signal pipeline settings (environment only). Two versions are derived from them:

  classification version  sc1-<hash>  ruleset + LLM settings: a change re-classifies every (article, brand) pair
  eligibility policy      sp1-<hash>  acceptance thresholds: a change re-evaluates every automatically decided event
"""

import hashlib
import json
from dataclasses import asdict, dataclass
from functools import lru_cache

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.signals.rules import RULESET


@dataclass(frozen=True)
class EligibilityPolicy:
    """Automatic acceptance thresholds (experimental heuristics, not fitted to outcomes)."""

    # A single article is enough when its signal is STRONG (explicit pattern in the title/lead, brand responsible).
    single_source_min_strength: str = "strong"
    # A MODERATE signal needs this many independent stories (syndicated copies count once).
    moderate_min_independent_stories: int = 2
    # Context signals (funding, expansion) are accepted only with high evidence confidence.
    context_signals_need_high_confidence: bool = True
    # Evidence older than this (newest supporting article) is not accepted automatically.
    max_evidence_age_days: int = 45
    # Provisional (auto-registered) brands must be named in the supporting quote or title.
    provisional_requires_named_brand: bool = True
    # Phase 15C: operational / industrial / corporate-finance activity (rules.assess -> 'unlikely') is rejected as
    # not creator-marketing activity. Business-audience activity is NOT held back: matching checks audience fit.
    reject_unlikely_marketing: bool = True

    @property
    def version(self) -> str:
        payload = json.dumps(asdict(self) | {"ruleset": RULESET}, sort_keys=True)
        return f"sp2-{hashlib.sha256(payload.encode()).hexdigest()[:10]}"

    def as_dict(self) -> dict:
        return asdict(self) | {"ruleset": RULESET, "version": self.version}


class SignalSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=None, extra="ignore", case_sensitive=False)

    database_url: str
    signals_enabled: bool = True

    # Eligibility policy (versioned)
    signals_moderate_min_stories: int = Field(default=2, ge=1, le=20)
    signals_max_evidence_age_days: int = Field(default=45, ge=1, le=3650)

    # Bounded work per cycle
    signals_classify_batch: int = Field(default=300, ge=1, le=10_000)
    signals_evaluate_batch: int = Field(default=200, ge=1, le=10_000)
    signals_max_attempts: int = Field(default=5, ge=1, le=50)
    signals_retry_backoff_seconds: int = Field(default=300, ge=0, le=86_400)
    signals_reevaluate_hours: float = Field(default=12, gt=0, le=24 * 30)  # re-check accepted auto events (age)

    # Local LLM only for uncertain pairs (title mentions the brand with commercial words but no rule matched).
    # off | ollama (local) | gemini (hosted free tier; public article text only; metered, see agents.llm.factory)
    signals_llm_provider: str = Field(default="off", pattern=r"^(off|ollama|gemini)$")
    signals_llm_max_calls: int = Field(default=3, ge=0, le=100)
    signals_llm_timeout_seconds: float = Field(default=90, gt=0, le=900)
    signals_llm_max_attempts: int = Field(default=2, ge=1, le=10)
    ollama_base_url: str = Field(default="http://ollama:11434", max_length=200)
    ollama_model: str = Field(default="qwen3:1.7b", min_length=1, max_length=100)
    signals_llm_num_ctx: int = Field(default=2048, ge=1024, le=32768)

    # Ask the matching worker to re-score (admin_jobs 'rescore') when eligible events change.
    signals_trigger_rescore: bool = True

    @property
    def policy(self) -> EligibilityPolicy:
        return EligibilityPolicy(moderate_min_independent_stories=self.signals_moderate_min_stories,
                                 max_evidence_age_days=self.signals_max_evidence_age_days)

    @property
    def llm_model(self) -> str:
        if self.signals_llm_provider == "gemini":
            from app.agents.llm.factory import get_gemini_settings

            return get_gemini_settings().model_for("signals")
        return self.ollama_model

    @property
    def classification_version(self) -> str:
        payload = json.dumps({"ruleset": RULESET, "llm": self.signals_llm_provider,
                              "model": self.llm_model if self.signals_llm_provider != "off" else None},
                             sort_keys=True)
        return f"sc1-{hashlib.sha256(payload.encode()).hexdigest()[:10]}"


@lru_cache
def get_signal_settings() -> SignalSettings:
    return SignalSettings()  # type: ignore[call-arg]
