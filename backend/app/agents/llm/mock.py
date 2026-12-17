"""Deterministic scripted provider for tests: replays a list of responses (or calls a function
with the request). Never used by the CLI."""

from __future__ import annotations

from collections.abc import Callable, Sequence

from app.agents.llm.base import LLMError, LLMRequest, LLMResponse, LLMUsage, ToolCall


def call(name: str, **arguments) -> LLMResponse:
    return LLMResponse(content="", tool_calls=(ToolCall(name=name, arguments=arguments),),
                       usage=LLMUsage(input_tokens=100, output_tokens=20))


def text(content: str) -> LLMResponse:
    return LLMResponse(content=content, usage=LLMUsage(input_tokens=100, output_tokens=20))


class MockProvider:
    name = "mock"

    def __init__(self, script: Sequence[LLMResponse | Exception] | Callable[[LLMRequest], LLMResponse],
                 model: str = "mock-model") -> None:
        self.model = model
        self._script = script
        self.requests: list[LLMRequest] = []

    def complete(self, request: LLMRequest) -> LLMResponse:
        self.requests.append(request)
        if callable(self._script):
            return self._script(request)
        index = len(self.requests) - 1
        if index >= len(self._script):
            raise LLMError("mock script exhausted")
        item = self._script[index]
        if isinstance(item, Exception):
            raise item
        return item


class DemandProbePolicy:
    """LLM_PROVIDER=mock for the CLI: a fixed, non-intelligent policy used to smoke-test the
    pipeline without a model. It reads creator demand, runs one stored-article search for the
    top category and then finishes WITHOUT a finding (it cannot judge evidence, so it never
    submits). Its output is labelled as coming from the mock provider."""

    name = "mock"
    model = "demand-probe-policy"

    def __init__(self) -> None:
        self.turn = 0

    def complete(self, request: LLMRequest) -> LLMResponse:
        import json

        self.turn += 1
        if self.turn == 1:
            return call("get_creator_demand", reason="read aggregated creator demand")
        if self.turn == 2:
            last = request.messages[-1].content if request.messages else "{}"
            try:
                categories = json.loads(last).get("categories") or []
            except ValueError:
                categories = []
            top = categories[0]["label"] if categories else "brand"
            return call("search_articles", query=f"{top} launch campaign influencer", limit=5,
                        reason="look for recent brand activity in the top category")
        return call("finish", outcome="no_finding",
                    summary="Mock provider: no model reasoning available, so no finding is submitted.")
