"""Provider-neutral request/response types for tool-using chat models."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal, Protocol


class LLMError(Exception):
    """Any provider failure. `transient` = worth one more attempt (timeouts, 5xx, connection)."""

    def __init__(self, message: str, *, transient: bool = False) -> None:
        super().__init__(message)
        self.message = message
        self.transient = transient


class QuotaExhausted(LLMError):
    """A local daily limit (or the provider's quota) is used up: defer the work, do not retry now."""

    def __init__(self, message: str) -> None:
        super().__init__(message, transient=False)


class OutboundRefused(LLMError):
    """The outbound privacy check refused to send this request (never a provider failure)."""


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    parameters: dict[str, Any]  # JSON Schema of the arguments object


@dataclass(frozen=True)
class ToolCall:
    name: str
    arguments: Any  # raw, UNVALIDATED (dict expected); validated by the tool registry
    call_id: str | None = None
    # Opaque provider metadata that must be sent back unchanged with this call (e.g. Gemini thoughtSignature).
    # Never interpreted, logged or stored.
    provider_data: dict | None = field(default=None, compare=False, repr=False)


@dataclass(frozen=True)
class LLMMessage:
    role: Literal["system", "user", "assistant", "tool"]
    content: str
    tool_calls: tuple[ToolCall, ...] = ()
    tool_name: str | None = None  # for role="tool"


@dataclass(frozen=True)
class LLMUsage:
    input_tokens: int | None = None
    output_tokens: int | None = None


@dataclass(frozen=True)
class LLMRequest:
    system: str
    messages: tuple[LLMMessage, ...]
    tools: tuple[ToolSpec, ...] = ()
    response_schema: dict[str, Any] | None = None  # structured final output (JSON Schema)
    max_output_tokens: int = 600
    timeout_seconds: float = 120
    temperature: float = 0.0


@dataclass(frozen=True)
class LLMResponse:
    content: str
    tool_calls: tuple[ToolCall, ...] = ()
    usage: LLMUsage = field(default_factory=LLMUsage)
    finish_reason: str | None = None


class LLMProvider(Protocol):
    name: str
    model: str

    def complete(self, request: LLMRequest) -> LLMResponse: ...
