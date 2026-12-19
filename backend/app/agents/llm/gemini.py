"""Hosted inference through the Gemini API (REST `v1beta/models/{model}:generateContent`; native function calling,
JSON-schema output). Free tier only: this code never enables billing, and a billing/permission refusal is treated
as "provider unavailable", never worked around.

Data policy (Phase 15E): Gemini free-tier content may be used by Google to improve its products, so only PUBLIC
research data is sent (news text, public web pages, registered brand facts, taxonomy labels). Callers are chosen
accordingly (pitch drafting, which uses private creator data, can never select this provider), and every request
passes `OutboundGuard` first: e-mail addresses are redacted and a request containing a configured secret value is
refused. The API key travels only in the `x-goog-api-key` header (never in URLs, logs, errors or prompts)."""

from __future__ import annotations

import json
import os
import re
import threading
import time
from typing import Any

import httpx

from app.agents.llm.base import (
    LLMError,
    LLMMessage,
    LLMRequest,
    LLMResponse,
    LLMUsage,
    OutboundRefused,
    QuotaExhausted,
    ToolCall,
)

DEFAULT_BASE_URL = "https://generativelanguage.googleapis.com/v1beta"
_EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+")
_SECRET_NAME = re.compile(r"(KEY|SECRET|TOKEN|PASSWORD|PASSWD|DATABASE_URL)", re.IGNORECASE)
_NO_OUTPUT = {"MALFORMED_FUNCTION_CALL", "UNEXPECTED_TOOL_CALL", "TOO_MANY_TOOL_CALLS", "MALFORMED_RESPONSE"}
_BLOCKED = {"SAFETY", "RECITATION", "BLOCKLIST", "PROHIBITED_CONTENT", "SPII", "LANGUAGE"}


class OutboundGuard:
    """Last line of defence before data leaves the machine. Not a substitute for choosing public inputs."""

    def __init__(self, secrets: list[str] | None = None) -> None:
        if secrets is None:
            secrets = [v for k, v in os.environ.items() if _SECRET_NAME.search(k) and v and len(v) >= 12]
        self._secrets = [s for s in secrets if s]

    def clean(self, text: str) -> str:
        for secret in self._secrets:
            if secret in text:
                raise OutboundRefused("outbound privacy check refused the request (secret-like value)")
        return _EMAIL.sub("[email removed]", text)

    def clean_obj(self, value: Any) -> Any:
        if isinstance(value, str):
            return self.clean(value)
        if isinstance(value, dict):
            return {k: self.clean_obj(v) for k, v in value.items()}
        if isinstance(value, list | tuple):
            return [self.clean_obj(v) for v in value]
        return value


class GeminiProvider:
    name = "gemini"

    def __init__(self, api_key: str, model: str, *, base_url: str = DEFAULT_BASE_URL, timeout: float = 60,
                 thinking_level: str | None = None, min_output_tokens: int = 256, min_interval_seconds: float = 0,
                 client: httpx.Client | None = None, guard: OutboundGuard | None = None,
                 monotonic=time.monotonic, sleep=time.sleep) -> None:
        if not api_key:
            raise LLMError("GEMINI_API_KEY is not set")
        if not model:
            raise LLMError("no Gemini model configured (GEMINI_MODEL)")
        self.model = model
        self.base_url = base_url.rstrip("/")
        self.thinking_level = (thinking_level or "").upper() or None
        self.min_output_tokens = min_output_tokens
        self.min_interval = min_interval_seconds
        self._headers = {"x-goog-api-key": api_key, "content-type": "application/json"}
        self._client = client or httpx.Client(timeout=timeout, trust_env=False)
        self._guard = guard or OutboundGuard()
        self._monotonic, self._sleep = monotonic, sleep
        self._last_call: float | None = None
        self._lock = threading.Lock()

    def close(self) -> None:
        self._client.close()

    # ------------------------------------------------------------------ request mapping
    def _contents(self, messages: tuple[LLMMessage, ...]) -> list[dict]:
        out: list[dict] = []
        pending_ids: list[str | None] = []
        for m in messages:
            if m.role == "assistant":
                parts: list[dict] = []
                if m.content:
                    parts.append({"text": m.content})
                for c in m.tool_calls:
                    fc: dict[str, Any] = {"name": c.name, "args": c.arguments if isinstance(c.arguments, dict) else {}}
                    if c.call_id:
                        fc["id"] = c.call_id
                    part: dict[str, Any] = {"functionCall": fc}
                    signature = (c.provider_data or {}).get("thoughtSignature")
                    if signature:
                        part["thoughtSignature"] = signature  # must be returned unchanged
                    parts.append(part)
                    pending_ids.append(c.call_id)
                if parts:  # an empty model turn (e.g. after an empty reply) is dropped, never sent as empty text
                    out.append({"role": "model", "parts": parts})
            elif m.role == "tool":
                try:
                    payload = json.loads(m.content)
                except ValueError:
                    payload = m.content
                fr: dict[str, Any] = {"name": m.tool_name or "tool",
                                      "response": payload if isinstance(payload, dict) else {"result": payload}}
                call_id = pending_ids.pop(0) if pending_ids else None
                if call_id:
                    fr["id"] = call_id
                out.append({"role": "user", "parts": [{"functionResponse": fr}]})
            else:  # user (system goes to systemInstruction)
                out.append({"role": "user", "parts": [{"text": m.content}]})
        return out

    def _body(self, request: LLMRequest) -> dict:
        gen: dict[str, Any] = {"maxOutputTokens": max(request.max_output_tokens, self.min_output_tokens),
                               "temperature": request.temperature}
        if self.thinking_level:
            gen["thinkingConfig"] = {"thinkingLevel": self.thinking_level}
        if request.response_schema is not None:
            gen["responseMimeType"] = "application/json"
            gen["responseJsonSchema"] = request.response_schema
        body: dict[str, Any] = {"contents": self._contents(request.messages), "generationConfig": gen}
        if request.system:
            body["systemInstruction"] = {"parts": [{"text": request.system}]}
        if request.tools:
            body["tools"] = [{"functionDeclarations": [
                {"name": t.name, "description": t.description, "parametersJsonSchema": t.parameters}
                for t in request.tools]}]
            body["toolConfig"] = {"functionCallingConfig": {"mode": "AUTO"}}
        return self._guard.clean_obj(body)

    # ------------------------------------------------------------------ call
    def _pace(self) -> None:
        if not self.min_interval:
            return
        with self._lock:
            now = self._monotonic()
            if self._last_call is not None and now - self._last_call < self.min_interval:
                self._sleep(self.min_interval - (now - self._last_call))
            self._last_call = self._monotonic()

    def complete(self, request: LLMRequest) -> LLMResponse:
        body = self._body(request)  # may raise OutboundRefused before anything is sent
        self._pace()
        url = f"{self.base_url}/models/{self.model}:generateContent"
        try:
            resp = self._client.post(url, json=body, headers=self._headers, timeout=request.timeout_seconds)
        except httpx.TimeoutException:
            raise LLMError(f"model call timed out after {request.timeout_seconds:.0f}s", transient=True) from None
        except httpx.TransportError as exc:
            raise LLMError(f"cannot reach Gemini ({type(exc).__name__})", transient=True) from None
        if resp.status_code != 200:
            raise _http_error(resp)
        try:
            data = resp.json()
        except ValueError:
            raise LLMError("Gemini returned a non-JSON response", transient=True) from None
        return _parse(data)

    def probe(self, get=None) -> dict:
        """GET models/{model}: confirms the key works and the configured model is served to this project."""
        try:
            resp = (get or self._client.get)(f"{self.base_url}/models/{self.model}", headers=self._headers,
                                             timeout=10)
        except httpx.HTTPError as exc:
            return {"status": "unreachable", "error": type(exc).__name__}
        if resp.status_code == 200:
            info = resp.json() if resp.content else {}
            methods = info.get("supportedGenerationMethods") or []
            if methods and "generateContent" not in methods:
                return {"status": "model_unsupported"}
            return {"status": "ok", "input_token_limit": info.get("inputTokenLimit"),
                    "output_token_limit": info.get("outputTokenLimit"), "thinking": info.get("thinking")}
        return {"status": {401: "unauthorized", 403: "forbidden", 404: "model_missing",
                           429: "rate_limited"}.get(resp.status_code, f"http_{resp.status_code}")}


def _error_detail(resp: httpx.Response) -> tuple[str, str]:
    try:
        err = (resp.json() or {}).get("error") or {}
    except ValueError:
        err = {}
    status = str(err.get("status") or err.get("code") or "")
    message = str(err.get("message") or "")
    return status, message


def _http_error(resp: httpx.Response) -> LLMError:
    status, message = _error_detail(resp)
    code = resp.status_code
    lowered = f"{status} {message}".lower()
    if code == 429:
        if "per day" in lowered or "daily" in lowered or "quota_exceeded" in lowered or "perday" in lowered:
            return QuotaExhausted("Gemini rate limit: daily quota exhausted (429)")
        # retried later by the provider gate, not immediately (retrying a rate limit only burns quota)
        return LLMError(f"Gemini rate limit (429 {status or 'RESOURCE_EXHAUSTED'})")
    if code in (401, 402, 403):
        # never auto-upgrade or enable billing: treat as unavailable until the operator acts
        hint = "free tier verification or billing required" if (
            "billing" in lowered or "free_tier" in lowered or code == 402) else "API key or model access"
        return LLMError(f"Gemini unavailable: HTTP {code} ({hint})")
    if code == 404:
        return LLMError("Gemini unavailable: model not found for this project (HTTP 404)")
    if code == 400:
        detail = _EMAIL.sub("[email]", message)[:160]  # provider's reason (schema/argument), never our key
        return LLMError(f"Gemini rejected the request (400 {status or 'INVALID_ARGUMENT'}: {detail})")
    if code >= 500:
        return LLMError(f"Gemini returned HTTP {code}", transient=True)
    return LLMError(f"Gemini returned HTTP {code}")


def _parse(data: dict) -> LLMResponse:
    usage_raw = data.get("usageMetadata") or {}
    usage = LLMUsage(
        input_tokens=(usage_raw.get("promptTokenCount") or 0) + (usage_raw.get("toolUsePromptTokenCount") or 0)
        if usage_raw else None,
        output_tokens=(usage_raw.get("candidatesTokenCount") or 0) + (usage_raw.get("thoughtsTokenCount") or 0)
        if usage_raw else None)
    block = (data.get("promptFeedback") or {}).get("blockReason")
    if block:
        raise LLMError(f"Gemini declined the prompt ({block})")
    candidates = data.get("candidates") or []
    if not candidates:
        return LLMResponse(content="", usage=usage, finish_reason="NO_CANDIDATE")
    cand = candidates[0] or {}
    finish = cand.get("finishReason")
    parts = ((cand.get("content") or {}).get("parts")) or []
    texts, calls = [], []
    for part in parts:
        if not isinstance(part, dict) or part.get("thought"):
            continue  # private reasoning summaries are never read or stored
        if "functionCall" in part:
            fc = part.get("functionCall") or {}
            args = fc.get("args")
            if isinstance(args, str):
                try:
                    args = json.loads(args)
                except ValueError:
                    pass
            extra = {"thoughtSignature": part["thoughtSignature"]} if part.get("thoughtSignature") else None
            calls.append(ToolCall(name=str(fc.get("name", "")), arguments=args, call_id=fc.get("id"),
                                  provider_data=extra))
        elif isinstance(part.get("text"), str):
            texts.append(part["text"])
    if finish in _BLOCKED and not texts and not calls:
        raise LLMError(f"Gemini declined to answer ({finish})")
    if finish in _NO_OUTPUT:
        calls = []  # malformed / unexpected tool call: an invalid output, counted by the caller
    return LLMResponse(content="".join(texts), tool_calls=tuple(calls), usage=usage, finish_reason=finish)
