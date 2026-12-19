"""LLM provider abstraction. Implementations: OllamaProvider (local), GeminiProvider (hosted, free tier, public data
only; metered by app.agents.llm.usage), MockProvider (tests). The agent never depends on a specific vendor."""

from app.agents.llm.base import (
    LLMError,
    LLMMessage,
    LLMProvider,
    LLMRequest,
    LLMResponse,
    LLMUsage,
    OutboundRefused,
    QuotaExhausted,
    ToolCall,
    ToolSpec,
)

__all__ = ["LLMError", "LLMMessage", "LLMProvider", "LLMRequest", "LLMResponse", "LLMUsage", "OutboundRefused",
           "QuotaExhausted", "ToolCall", "ToolSpec"]


def build_provider(settings, *, sessions=None, purpose: str = "research_agent") -> LLMProvider:
    if settings.llm_provider == "gemini":
        from app.agents.llm.factory import build_gemini

        return build_gemini(purpose, sessions=sessions)
    if settings.llm_provider == "ollama":
        from app.agents.llm.ollama import OllamaProvider

        return OllamaProvider(settings.ollama_base_url, settings.ollama_model, num_ctx=settings.ollama_num_ctx,
                              keep_alive=settings.ollama_keep_alive, timeout=settings.llm_timeout_seconds)
    raise ValueError(f"LLM_PROVIDER={settings.llm_provider!r} cannot be built from settings (mock is test-only)")
