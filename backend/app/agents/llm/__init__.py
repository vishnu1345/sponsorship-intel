"""LLM provider abstraction. Implementations: OllamaProvider (local), MockProvider (tests).
Paid providers (Claude, OpenAI, Gemini…) can be added later by implementing LLMProvider; the
agent never depends on a specific vendor."""

from app.agents.llm.base import (
    LLMError,
    LLMMessage,
    LLMProvider,
    LLMRequest,
    LLMResponse,
    LLMUsage,
    ToolCall,
    ToolSpec,
)

__all__ = ["LLMError", "LLMMessage", "LLMProvider", "LLMRequest", "LLMResponse", "LLMUsage", "ToolCall", "ToolSpec"]


def build_provider(settings) -> LLMProvider:
    if settings.llm_provider == "ollama":
        from app.agents.llm.ollama import OllamaProvider

        return OllamaProvider(settings.ollama_base_url, settings.ollama_model, num_ctx=settings.ollama_num_ctx,
                              keep_alive=settings.ollama_keep_alive, timeout=settings.llm_timeout_seconds)
    raise ValueError(f"LLM_PROVIDER={settings.llm_provider!r} cannot be built from settings (mock is test-only)")
