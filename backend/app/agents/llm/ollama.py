"""Local inference through Ollama's /api/chat (native tool calling, JSON-schema output).

The base URL is operator configuration (e.g. http://ollama:11434 on the internal Compose network),
never model- or content-controlled. `think: false` is always sent: the agent never requests or
stores a model's private reasoning trace."""

from __future__ import annotations

import json
from typing import Any

import httpx

from app.agents.llm.base import LLMError, LLMMessage, LLMRequest, LLMResponse, LLMUsage, ToolCall


class OllamaProvider:
    name = "ollama"

    def __init__(self, base_url: str, model: str, *, num_ctx: int = 8192, keep_alive: str = "5m",
                 timeout: float = 120, client: httpx.Client | None = None) -> None:
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.num_ctx = num_ctx
        self.keep_alive = keep_alive
        self._client = client or httpx.Client(timeout=timeout, trust_env=False)

    def close(self) -> None:
        self._client.close()

    @staticmethod
    def _message(m: LLMMessage) -> dict[str, Any]:
        out: dict[str, Any] = {"role": m.role, "content": m.content}
        if m.tool_calls:
            out["tool_calls"] = [{"function": {"name": c.name, "arguments": c.arguments}} for c in m.tool_calls]
        if m.role == "tool" and m.tool_name:
            out["tool_name"] = m.tool_name
        return out

    def complete(self, request: LLMRequest) -> LLMResponse:
        body: dict[str, Any] = {
            "model": self.model,
            "messages": [{"role": "system", "content": request.system}, *(self._message(m) for m in request.messages)],
            "stream": False,
            "think": False,
            "keep_alive": self.keep_alive,
            "options": {"temperature": request.temperature, "num_predict": request.max_output_tokens,
                        "num_ctx": self.num_ctx},
        }
        if request.tools:
            body["tools"] = [{"type": "function", "function": {"name": t.name, "description": t.description,
                                                               "parameters": t.parameters}} for t in request.tools]
        if request.response_schema is not None:
            body["format"] = request.response_schema
        try:
            resp = self._client.post(f"{self.base_url}/api/chat", json=body, timeout=request.timeout_seconds)
        except httpx.TimeoutException:
            raise LLMError(f"model call timed out after {request.timeout_seconds:.0f}s", transient=True) from None
        except httpx.TransportError as exc:
            raise LLMError(f"cannot reach Ollama ({type(exc).__name__})", transient=True) from None
        if resp.status_code == 404:
            raise LLMError(f"model {self.model!r} is not available in Ollama (pull it first)")
        if resp.status_code >= 500:
            raise LLMError(f"Ollama returned HTTP {resp.status_code}", transient=True)
        if resp.status_code != 200:
            raise LLMError(f"Ollama returned HTTP {resp.status_code}")
        try:
            data = resp.json()
            message = data.get("message") or {}
        except (ValueError, AttributeError):
            raise LLMError("Ollama returned a non-JSON response") from None
        calls = []
        for raw in message.get("tool_calls") or []:
            fn = (raw or {}).get("function") or {}
            args = fn.get("arguments")
            if isinstance(args, str):  # some models return a JSON string
                try:
                    args = json.loads(args)
                except ValueError:
                    pass
            calls.append(ToolCall(name=str(fn.get("name", "")), arguments=args, call_id=raw.get("id")))
        return LLMResponse(
            content=str(message.get("content") or ""),
            tool_calls=tuple(calls),
            usage=LLMUsage(input_tokens=data.get("prompt_eval_count"), output_tokens=data.get("eval_count")),
            finish_reason=data.get("done_reason"),
        )
