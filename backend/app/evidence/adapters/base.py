"""Source adapter contract (MS1). An adapter knows how to DISCOVER items at one kind of source, FETCH them through the
shared safe-fetch gateway, NORMALIZE a raw document into an EvidenceDraft, EXTRACT signal candidates from it and
VALIDATE them. PERSISTENCE, quotas, retries, checkpoints, leases and metrics belong to the runner, never to adapters.

Adapters are disabled until enabled in `adapter_state` (and the master switch EVIDENCE_ADAPTERS_ENABLED is on). They
may only reach the network through `AdapterContext.gateway` (SSRF guard, robots.txt, size/time limits, rate limit, quota).
MS1 ships no adapter that contacts an external source: the only registered adapter wraps the existing news pipeline.
"""

from __future__ import annotations

import time
from abc import ABC, abstractmethod
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from app.evidence.service import EvidenceDraft
from app.evidence.taxonomy import SIGNAL_TAXONOMY, class_of
from app.evidence.text import quote_in_text

ACCESS_MODES = ("public_web", "official_api", "manual", "internal")


@dataclass(frozen=True)
class RateLimit:
    requests_per_minute: int = 20
    per_host_delay_seconds: float = 5.0


@dataclass(frozen=True)
class Quota:
    max_requests_per_day: int | None = 500       # None = unlimited (internal adapters only)
    max_items_per_run: int = 50
    max_requests_per_run: int | None = None      # hard cap on fetches per run (in addition to the daily quota)
    max_runtime_seconds: int | None = None       # hard wall-clock cap per run


@dataclass(frozen=True)
class RetryPolicy:
    max_attempts: int = 3                         # per request, transient failures only
    backoff_base_seconds: float = 2.0
    backoff_max_seconds: float = 60.0
    run_failure_backoff_seconds: int = 900        # after a failed run; doubles per consecutive failure, capped at 6 h


@dataclass(frozen=True)
class Capabilities:
    discover: bool = False
    fetch: bool = False
    extract_signals: bool = True
    incremental: bool = True                      # honours checkpoints
    requires_credentials: bool = False
    robots_required: bool = True
    access: str = "public_web"                    # one of ACCESS_MODES
    source_types: tuple[str, ...] = ()            # evidence source types it produces


@dataclass(frozen=True)
class AdapterSpec:
    key: str
    display_name: str
    version: str
    capabilities: Capabilities
    rate_limit: RateLimit = RateLimit()
    quota: Quota = Quota()
    retry: RetryPolicy = RetryPolicy()
    default_enabled: bool = False
    restriction_note: str = ""                    # access restrictions / terms to respect, shown to operators


@dataclass(frozen=True)
class DiscoveredItem:
    ref: str                                      # URL or source-specific id
    meta: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class RawDocument:
    ref: str
    content: str
    fetched_at: datetime
    content_type: str | None = None
    http_status: int | None = None
    meta: dict[str, Any] = field(default_factory=dict)


@dataclass
class SignalCandidate:
    signal_type: str
    subject_name: str
    quote: str | None = None
    subject_domain: str | None = None
    country: str | None = None
    categories: tuple[str, ...] = ()
    platform: str | None = None
    compensation_type: str = "unknown"
    compensation_basis: str | None = None
    compensation_quote: str | None = None
    topic_key: str = ""
    requirements: dict[str, Any] | None = None
    requirements_quote: str | None = None
    effective_at: datetime | None = None
    expires_at: datetime | None = None
    summary: str | None = None
    role: str = "primary"
    reasons: tuple[str, ...] = ()


class AccessDenied(Exception):
    """robots.txt or policy forbids this fetch."""


class QuotaExceeded(Exception):
    pass


@dataclass
class AdapterContext:
    spec: AdapterSpec
    gateway: Any                                  # SafeFetchGateway (or a test double with the same interface)
    now: Callable[[], datetime]
    checkpoint: dict[str, Any]
    state: dict[str, Any] = field(default_factory=dict)   # per-run scratch (budgets, counters); never persisted


class SourceAdapter(ABC):
    spec: AdapterSpec

    def discover(self, ctx: AdapterContext) -> Iterator[DiscoveredItem]:
        raise NotImplementedError(f"{self.spec.key} does not discover items")

    def fetch(self, ctx: AdapterContext, item: DiscoveredItem) -> RawDocument:
        raise NotImplementedError(f"{self.spec.key} does not fetch items")

    @abstractmethod
    def normalize(self, raw: RawDocument) -> EvidenceDraft | None: ...

    @abstractmethod
    def extract(self, draft: EvidenceDraft) -> list[SignalCandidate]: ...

    def validate(self, draft: EvidenceDraft, candidates: list[SignalCandidate]) -> tuple[list[SignalCandidate], list[str]]:
        return default_validate(draft, candidates)

    def prepare_candidates(self, session, ctx: AdapterContext, draft: EvidenceDraft, evidence, candidates):
        return candidates

    def persist_observation(self, session, ctx: AdapterContext, item, raw, metrics) -> bool:
        """Handle a transport/state observation atomically when no standard evidence draft applies."""
        return False

    def after_persist(self, session, ctx: AdapterContext, draft: EvidenceDraft, evidence, signals: list) -> None:
        """Adapter-specific bookkeeping inside the persistence transaction (e.g. availability, revalidation schedule)."""

    def handle_failure(self, session, ctx: AdapterContext, item: DiscoveredItem, exc: BaseException) -> bool:
        """Called in its own transaction when an item failed; return True if the failure was an expected, recorded outcome
        (e.g. a revalidated page that is gone) and should not count as an item error."""
        return False

    def advance_checkpoint(self, checkpoint: dict[str, Any], item: DiscoveredItem, draft: EvidenceDraft) -> dict[str, Any]:
        return checkpoint


def default_validate(draft: EvidenceDraft, candidates: list[SignalCandidate]) -> tuple[list[SignalCandidate], list[str]]:
    """Reject candidates that cannot be supported: unknown type, no subject, or (for creator-engagement signals) no
    verbatim quote from the observed text. Returns (kept, problems)."""
    kept, problems = [], []
    for c in candidates:
        if c.signal_type not in SIGNAL_TAXONOMY:
            problems.append(f"unknown_type:{c.signal_type}")
        elif not c.subject_name or not c.subject_name.strip():
            problems.append("missing_subject")
        elif class_of(c.signal_type) == "sponsorship_signal" and not quote_in_text(c.quote, draft.observed_text):
            problems.append(f"no_verbatim_quote:{c.signal_type}")
        else:
            kept.append(c)
    return kept, problems


class SafeFetchGateway:
    """The only way adapters reach the network. Wraps the existing SSRF-safe FeedFetcher (HTTPS/public IPs, pinned DNS,
    redirects re-checked, size/time limits) and RobotsPolicy, and adds the adapter's request quota and rate limit."""

    def __init__(self, fetcher, robots, spec: AdapterSpec, *, max_requests: int | None = None,
                 sleep: Callable[[float], object] = time.sleep, monotonic: Callable[[], float] = time.monotonic,
                 count_http_attempts: bool = False, url_allowed: Callable[[str], bool] | None = None) -> None:
        self.fetcher, self.robots, self.spec = fetcher, robots, spec
        self.max_requests = max_requests
        self.requests = 0
        self.count_http_attempts, self.url_allowed = count_http_attempts, url_allowed
        self.on_request: Callable[[], None] | None = None
        self.before_charge: Callable[[str], None] | None = None
        self._sleep, self._monotonic, self._last = sleep, monotonic, None

    def _before_request(self, url: str) -> None:
        if self.max_requests is not None and self.requests >= self.max_requests:
            raise QuotaExceeded(self.spec.key)
        if self.url_allowed is not None and not self.url_allowed(url):
            raise AccessDenied("destination outside adapter access policy")
        if self.spec.capabilities.robots_required and self.robots is not None and not self.robots.allowed(url):
            raise AccessDenied(f"robots.txt disallows {url}")
        self._charge_attempt(url)

    def before_robots_request(self, url: str) -> None:
        """For adapters that meter robots traffic, constrain and charge each hop without recursive policy lookup."""
        from urllib.parse import urlsplit
        if urlsplit(url).path != "/robots.txt" or self.url_allowed is None or not self.url_allowed(url):
            raise AccessDenied("robots redirect outside adapter policy")
        self._charge_attempt(url)

    def _charge_attempt(self, url: str) -> None:
        if self.max_requests is not None and self.requests >= self.max_requests:
            raise QuotaExceeded(self.spec.key)
        interval = 60.0 / max(1, self.spec.rate_limit.requests_per_minute)
        if self._last is not None and (wait := interval - (self._monotonic() - self._last)) > 0:
            self._sleep(wait)
        if self.before_charge is not None:
            self.before_charge(url)
        if self.on_request is not None:
            self.on_request()
        self.requests += 1
        self._last = self._monotonic()

    def get(self, url: str, **kwargs):
        if self.count_http_attempts:
            kwargs["before_request"] = self._before_request
        else:
            self._before_request(url)
        return self.fetcher.fetch(url, max_retries=self.spec.retry.max_attempts - 1, **kwargs)
