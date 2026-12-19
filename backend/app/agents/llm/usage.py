"""Metering for hosted LLM providers: daily request/token limits (shared by all workers, enforced in the database),
per-purpose request caps, and usage / failure / latency accounting in `llm_usage` (one row per day, provider, model
and purpose; the day follows the provider's quota reset, midnight America/Los_Angeles for Gemini).

A request is RESERVED before it is sent (requests + 1 under a transaction-scoped advisory lock); when the day's
request or token budget is used up the call raises QuotaExhausted without contacting the provider, so callers defer
the work. Tokens are added after the response. Nothing here can enable paid usage."""

from __future__ import annotations

import time
from dataclasses import dataclass
from datetime import date, datetime
from zoneinfo import ZoneInfo

from sqlalchemy import text

from app.agents.llm.base import LLMError, LLMRequest, LLMResponse, QuotaExhausted

USAGE_LOCK_KEY = 815_004_211
PURPOSES = ("research_agent", "signals", "enrichment", "recruitment", "youtube")
_RESET_TZ = ZoneInfo("America/Los_Angeles")


def quota_day(now: datetime | None = None) -> date:
    return (now.astimezone(_RESET_TZ) if now else datetime.now(_RESET_TZ)).date()


def parse_purpose_caps(raw: str) -> dict[str, int]:
    out: dict[str, int] = {}
    for item in (raw or "").split(","):
        if not item.strip():
            continue
        name, _, value = item.partition(":")
        name = name.strip()
        if name not in PURPOSES:
            raise ValueError(f"unknown purpose {name!r} (expected one of {', '.join(PURPOSES)})")
        out[name] = int(value)
        if out[name] < 0:
            raise ValueError("purpose caps must be >= 0")
    return out


@dataclass(frozen=True)
class Limits:
    daily_requests: int
    daily_tokens: int
    purpose_requests: dict[str, int]


class MeteredProvider:
    """Wraps an LLMProvider for one purpose. Same interface (name, model, complete)."""

    def __init__(self, inner, sessions, purpose: str, limits: Limits, *, now=None, monotonic=time.monotonic) -> None:
        if purpose not in PURPOSES:
            raise ValueError(f"unknown purpose {purpose!r}")
        self.inner, self.sessions, self.purpose, self.limits = inner, sessions, purpose, limits
        self.name, self.model = inner.name, inner.model
        self._now, self._monotonic = now, monotonic

    def remaining(self) -> dict:
        with self.sessions() as s:
            return remaining(s, self.name, self.purpose, self.limits, quota_day(self._now() if self._now else None))

    def _reserve(self, day: date) -> None:
        refused = None
        with self.sessions() as s, s.begin():
            s.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": USAGE_LOCK_KEY})
            left = remaining(s, self.name, self.purpose, self.limits, day)
            if left["requests"] <= 0 or left["tokens"] <= 0 or left["purpose_requests"] <= 0:
                _bump(s, day, self.name, self.model, self.purpose, quota_refusals=1)
                refused = ("tokens" if left["tokens"] <= 0 else
                           "requests" if left["requests"] <= 0 else f"{self.purpose} requests")
            else:
                _bump(s, day, self.name, self.model, self.purpose, requests=1)
        if refused:  # raised after the commit so the refusal is counted
            raise QuotaExhausted(f"{self.name} daily {refused} limit reached (local limit; resets at midnight PT)")

    def complete(self, request: LLMRequest) -> LLMResponse:
        day = quota_day(self._now() if self._now else None)
        self._reserve(day)
        started = self._monotonic()
        try:
            response = self.inner.complete(request)
        except LLMError as exc:
            ms = int((self._monotonic() - started) * 1000)
            with self.sessions() as s, s.begin():
                _bump(s, day, self.name, self.model, self.purpose, failures=1, latency_ms=ms,
                      rate_limited=int("rate limit" in exc.message or isinstance(exc, QuotaExhausted)))
            raise
        ms = int((self._monotonic() - started) * 1000)
        with self.sessions() as s, s.begin():
            _bump(s, day, self.name, self.model, self.purpose, latency_ms=ms,
                  input_tokens=response.usage.input_tokens or 0, output_tokens=response.usage.output_tokens or 0)
        return response

    def close(self) -> None:
        close = getattr(self.inner, "close", None)
        if close:
            close()


def remaining(s, provider: str, purpose: str, limits: Limits, day: date) -> dict:
    row = s.execute(text("""
        SELECT coalesce(sum(requests), 0), coalesce(sum(input_tokens + output_tokens), 0),
               coalesce(sum(requests) FILTER (WHERE purpose = :p), 0)
        FROM llm_usage WHERE day = :d AND provider = :prov"""), {"d": day, "prov": provider, "p": purpose}).one()
    cap = limits.purpose_requests.get(purpose, limits.daily_requests)
    return {"requests": limits.daily_requests - int(row[0]), "tokens": limits.daily_tokens - int(row[1]),
            "purpose_requests": cap - int(row[2])}


def _bump(s, day, provider, model, purpose, *, requests=0, input_tokens=0, output_tokens=0, failures=0,
          rate_limited=0, quota_refusals=0, latency_ms=None) -> None:
    s.execute(text("""
        INSERT INTO llm_usage (day, provider, model, purpose, requests, input_tokens, output_tokens, failures,
                               rate_limited, quota_refusals, latency_ms_total, latency_ms_max, timed_calls, updated_at)
        VALUES (:d, :prov, :m, :p, :rq, :it, :ot, :f, :rl, :qr, coalesce(:ms, 0), coalesce(:ms, 0),
                CASE WHEN :ms IS NULL THEN 0 ELSE 1 END, now())
        ON CONFLICT (day, provider, model, purpose) DO UPDATE SET
            requests = llm_usage.requests + EXCLUDED.requests,
            input_tokens = llm_usage.input_tokens + EXCLUDED.input_tokens,
            output_tokens = llm_usage.output_tokens + EXCLUDED.output_tokens,
            failures = llm_usage.failures + EXCLUDED.failures,
            rate_limited = llm_usage.rate_limited + EXCLUDED.rate_limited,
            quota_refusals = llm_usage.quota_refusals + EXCLUDED.quota_refusals,
            latency_ms_total = llm_usage.latency_ms_total + EXCLUDED.latency_ms_total,
            latency_ms_max = greatest(llm_usage.latency_ms_max, EXCLUDED.latency_ms_max),
            timed_calls = llm_usage.timed_calls + EXCLUDED.timed_calls,
            updated_at = now()"""),
              {"d": day, "prov": provider, "m": model, "p": purpose, "rq": requests, "it": input_tokens,
               "ot": output_tokens, "f": failures, "rl": rate_limited, "qr": quota_refusals, "ms": latency_ms})


def usage_today(s, now: datetime | None = None) -> list[dict]:
    rows = s.execute(text("""
        SELECT provider, model, purpose, requests, input_tokens, output_tokens, failures, rate_limited,
               quota_refusals, CASE WHEN timed_calls > 0 THEN latency_ms_total / timed_calls END AS avg_ms,
               latency_ms_max
        FROM llm_usage WHERE day = :d ORDER BY provider, purpose, model"""), {"d": quota_day(now)}).mappings()
    return [dict(r) for r in rows]
