"""Discovery agent settings (environment only)."""

from functools import lru_cache

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

DEFAULT_AGENT_USER_AGENT = (
    "SponsorshipIntelAgent/0.7 (+research agent; fetches public pages it found via search or stored articles; "
    "respects robots.txt)"
)


class AgentSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=None, extra="ignore", case_sensitive=False)

    database_url: str

    # Providers
    llm_provider: str = Field(default="ollama", pattern=r"^(ollama|gemini|mock)$")
    # Phase 15E: set for hosted providers. Tools then expose only public data and generic labels to the model
    # (e.g. creator demand as category labels without counts).
    agent_public_only: bool = False
    ollama_base_url: str = Field(default="http://ollama:11434", max_length=200)
    ollama_model: str = Field(default="qwen3:1.7b", min_length=1, max_length=100)
    ollama_num_ctx: int = Field(default=8192, ge=2048, le=131072)
    ollama_keep_alive: str = Field(default="5m", max_length=20)
    llm_timeout_seconds: float = Field(default=120, gt=0, le=1800)
    search_provider: str = Field(default="disabled", pattern=r"^(disabled|mock|searxng)$")
    searxng_base_url: str | None = Field(default=None, max_length=200)
    search_timeout_seconds: float = Field(default=15, gt=0, le=120)

    # Budgets (enforced in code, never only by instructions)
    agent_max_iterations: int = Field(default=12, ge=1, le=100)
    agent_max_tool_calls: int = Field(default=20, ge=1, le=200)
    agent_max_search_calls: int = Field(default=3, ge=0, le=50)
    agent_max_rss_calls: int = Field(default=5, ge=0, le=50)
    agent_max_webpage_fetches: int = Field(default=5, ge=0, le=50)
    agent_max_submissions: int = Field(default=1, ge=1, le=1)  # objective: at most ONE new finding per run
    agent_max_runtime_seconds: float = Field(default=300, gt=0, le=7200)
    agent_max_input_tokens: int = Field(default=60_000, ge=1000, le=2_000_000)   # cumulative per run
    agent_max_output_tokens: int = Field(default=4_000, ge=100, le=200_000)      # cumulative per run
    agent_max_output_tokens_per_call: int = Field(default=600, ge=50, le=8000)
    agent_max_tool_result_chars: int = Field(default=4_000, ge=500, le=50_000)
    agent_max_invalid_outputs: int = Field(default=3, ge=1, le=20)  # consecutive replies without a tool call

    # Web access (fetch_webpage); reuses the crawler's SSRF-pinned fetcher
    agent_user_agent: str = Field(default=DEFAULT_AGENT_USER_AGENT, min_length=8, max_length=256)
    agent_webpage_max_bytes: int = Field(default=2_000_000, ge=10_000, le=10_000_000)
    # Search (Phase 8): query embeddings from the article-processor's internal endpoint; empty -> keyword only
    query_embedding_url: str = Field(default="http://article-processor:8001", max_length=200)
    query_embedding_timeout_seconds: float = Field(default=5.0, gt=0, le=60)
    agent_respect_robots_txt: bool = True

    # Privacy: categories with fewer creators than this are reported as "<k", never exact
    agent_demand_min_count: int = Field(default=3, ge=1, le=100)

    def budgets(self) -> dict[str, float | int]:
        return {
            "max_iterations": self.agent_max_iterations, "max_tool_calls": self.agent_max_tool_calls,
            "max_search_calls": self.agent_max_search_calls, "max_rss_calls": self.agent_max_rss_calls,
            "max_webpage_fetches": self.agent_max_webpage_fetches, "max_submissions": self.agent_max_submissions,
            "max_runtime_seconds": self.agent_max_runtime_seconds, "max_input_tokens": self.agent_max_input_tokens,
            "max_output_tokens": self.agent_max_output_tokens,
            "max_output_tokens_per_call": self.agent_max_output_tokens_per_call,
            "max_tool_result_chars": self.agent_max_tool_result_chars,
            "max_invalid_outputs": self.agent_max_invalid_outputs,
        }


@lru_cache
def get_agent_settings() -> AgentSettings:
    return AgentSettings()  # type: ignore[call-arg]
