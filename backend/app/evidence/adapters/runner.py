"""Adapter runner: the only place that executes adapters. Per run it (1) checks the kill switches, enabled flag, back-off
and daily quota, (2) takes a lease on the adapter's state row (one runner per adapter; stale leases expire), (3) processes
each discovered item in its own transaction so one failure never blocks the rest, advancing the checkpoint only after the
item is persisted (restart-safe, idempotent), and (4) records metrics in `adapter_runs`. Retries of transient fetch
failures live in the gateway/fetcher; a failed run backs the adapter off exponentially (capped at 6 h)."""

from __future__ import annotations

import logging
import threading
import uuid
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.evidence.adapters import registry
from app.evidence.adapters.base import AdapterContext, QuotaExceeded, SafeFetchGateway, SourceAdapter
from app.evidence.config import EvidenceSettings, get_evidence_settings
from app.evidence.service import EvidenceLink, SignalDraft, ingest_evidence, record_signal
from app.models import AdapterRun, AdapterState

logger = logging.getLogger("app.evidence.runner")
MAX_FAILURE_BACKOFF_SECONDS = 6 * 3600


@dataclass
class RunReport:
    adapter_key: str
    status: str                                   # success | partial | failed | skipped
    reason: str | None = None
    metrics: dict[str, int] = field(default_factory=lambda: {
        "discovered": 0, "fetched": 0, "evidence_created": 0, "evidence_seen_again": 0, "evidence_revised": 0,
        "signals_recorded": 0, "candidates_rejected": 0, "item_errors": 0, "requests": 0})


def _sanitize(exc: BaseException) -> str:
    return f"{type(exc).__name__}: {str(exc)[:200]}"


class AdapterRunner:
    def __init__(self, sessions: sessionmaker[Session], gateway_factory, *, settings: EvidenceSettings | None = None,
                 now=lambda: datetime.now(UTC), stop: threading.Event | None = None,
                 sleep=time.sleep) -> None:
        self.sessions, self.gateway_factory = sessions, gateway_factory
        self.settings = settings or get_evidence_settings()
        self.now, self.stop, self._sleep = now, stop or threading.Event(), sleep

    # --- gating -----------------------------------------------------------------------------------------------

    def _claim(self, adapter: SourceAdapter) -> tuple[str | None, dict[str, Any], int | None, uuid.UUID | None]:
        spec = adapter.spec
        now = self.now()
        with self.sessions() as s, s.begin():
            st = s.get(AdapterState, spec.key, with_for_update=True)
            if st is None:
                s.add(AdapterState(adapter_key=spec.key, enabled=spec.default_enabled,
                                   disabled_reason=None if spec.default_enabled else "new adapters start disabled"))
                s.flush()
                st = s.get(AdapterState, spec.key, with_for_update=True)
            if not self.settings.evidence_adapters_enabled:
                return "master_switch_off", {}, None, None
            if spec.key in self.settings.disabled_adapters:
                return "disabled_by_config", {}, None, None
            if not st.enabled:
                return "disabled", {}, None, None
            if not (spec.capabilities.discover and spec.capabilities.fetch):
                return "not_runnable", {}, None, None
            if st.lease_until and st.lease_until > now:
                return "busy", {}, None, None
            if st.next_attempt_at and st.next_attempt_at > now:
                return "backoff", {}, None, None
            if st.quota_window_start is None or now - st.quota_window_start >= timedelta(days=1):
                st.quota_window_start, st.quota_used = now, 0
            remaining = None
            if spec.quota.max_requests_per_day is not None:
                remaining = spec.quota.max_requests_per_day - st.quota_used
                if remaining <= 0:
                    return "quota_exhausted", {}, None, None
            st.lease_until = now + timedelta(seconds=self.settings.adapter_lease_seconds)
            run = AdapterRun(adapter_key=spec.key, status="running", started_at=now)
            s.add(run)
            s.flush()
            return None, dict(st.checkpoint), remaining, run.id

    def run(self, adapter_key: str) -> RunReport:
        adapter = registry.get(adapter_key)
        spec = adapter.spec
        reason, checkpoint, remaining, run_id = self._claim(adapter)
        if reason:
            report = RunReport(adapter_key, "skipped", reason)
            self._record_skip(spec.key, reason)
            return report
        report = RunReport(adapter_key, "success")
        gateway = self.gateway_factory(spec, max_requests=remaining)
        ctx = AdapterContext(spec=spec, gateway=gateway, now=self.now, checkpoint=checkpoint)
        last_error: str | None = None
        try:
            for item in adapter.discover(ctx):
                if self.stop.is_set() or report.metrics["discovered"] >= spec.quota.max_items_per_run:
                    break
                report.metrics["discovered"] += 1
                try:
                    checkpoint = self._process(adapter, ctx, item, checkpoint, report)
                except QuotaExceeded:
                    report.reason = "quota_exhausted"
                    break
                except Exception as exc:  # per-item isolation
                    report.metrics["item_errors"] += 1
                    last_error = _sanitize(exc)
                    logger.warning("adapter.item_failed adapter=%s error=%s", spec.key, type(exc).__name__)
        except QuotaExceeded:
            report.reason = "quota_exhausted"
        except Exception as exc:  # discovery itself failed
            report.metrics["item_errors"] += 1
            last_error = _sanitize(exc)
        report.metrics["requests"] = getattr(gateway, "requests", 0)
        done = report.metrics["discovered"] - report.metrics["item_errors"]
        report.status = ("failed" if report.metrics["item_errors"] and done <= 0
                         else "partial" if report.metrics["item_errors"] else "success")
        self._finish(spec, run_id, report, checkpoint, last_error)
        return report

    # --- per item ---------------------------------------------------------------------------------------------

    def _process(self, adapter: SourceAdapter, ctx: AdapterContext, item, checkpoint: dict[str, Any], report: RunReport):
        raw = adapter.fetch(ctx, item)
        report.metrics["fetched"] += 1
        draft = adapter.normalize(raw)
        candidates = adapter.extract(draft) if adapter.spec.capabilities.extract_signals else []
        kept, problems = adapter.validate(draft, candidates)
        report.metrics["candidates_rejected"] += len(problems)
        with self.sessions() as s, s.begin():
            res = ingest_evidence(s, draft, settings=self.settings, now=self.now())
            report.metrics[{"created": "evidence_created", "observed_again": "evidence_seen_again",
                            "revised": "evidence_revised"}[res.outcome]] += 1
            for c in kept:
                record_signal(s, SignalDraft(
                    signal_type=c.signal_type, subject_name=c.subject_name, subject_domain=c.subject_domain,
                    country=c.country, categories=c.categories, topic_key=c.topic_key, platform=c.platform,
                    compensation_type=c.compensation_type, compensation_basis=c.compensation_basis,
                    effective_at=c.effective_at, expires_at=c.expires_at, requirements=c.requirements,
                    requirements_quote=c.requirements_quote, summary=c.summary, is_synthetic=draft.is_synthetic,
                    evidence=[EvidenceLink(res.evidence.id, c.role, c.quote)]), settings=self.settings, now=self.now())
                report.metrics["signals_recorded"] += 1
            new_checkpoint = adapter.advance_checkpoint(checkpoint, item, draft)
            st = s.get(AdapterState, adapter.spec.key, with_for_update=True)
            st.checkpoint = new_checkpoint  # same transaction as the evidence: restart-safe
        return new_checkpoint

    # --- bookkeeping ------------------------------------------------------------------------------------------

    def _record_skip(self, key: str, reason: str) -> None:
        with self.sessions() as s, s.begin():
            s.add(AdapterRun(adapter_key=key, status="skipped", started_at=self.now(), finished_at=self.now(),
                             error=reason))

    def _finish(self, spec, run_id, report: RunReport, checkpoint, error: str | None) -> None:
        now = self.now()
        with self.sessions() as s, s.begin():
            st = s.get(AdapterState, spec.key, with_for_update=True)
            run = s.get(AdapterRun, run_id)
            st.lease_until, st.last_run_at, st.last_status = None, now, report.status
            st.quota_used += report.metrics["requests"]
            if report.status == "failed":
                st.consecutive_failures += 1
                delay = min(spec.retry.run_failure_backoff_seconds * 2 ** (st.consecutive_failures - 1),
                            MAX_FAILURE_BACKOFF_SECONDS)
                st.next_attempt_at = now + timedelta(seconds=delay)
            else:
                st.consecutive_failures, st.next_attempt_at = 0, None
            run.status, run.finished_at, run.metrics = report.status, now, report.metrics
            run.checkpoint_after, run.error = checkpoint, error


def set_enabled(s: Session, adapter_key: str, enabled: bool, reason: str | None = None) -> None:
    registry.get(adapter_key)
    st = s.get(AdapterState, adapter_key, with_for_update=True)
    if st is None:
        st = AdapterState(adapter_key=adapter_key)
        s.add(st)
    st.enabled, st.disabled_reason = enabled, None if enabled else (reason or "disabled by operator")
    s.flush()


def adapter_overview(s: Session) -> list[dict[str, Any]]:
    states = {r.adapter_key: r for r in s.scalars(select(AdapterState))}
    out = []
    for spec in registry.specs():
        st = states.get(spec.key)
        out.append({"key": spec.key, "version": spec.version, "access": spec.capabilities.access,
                    "runnable": spec.capabilities.discover and spec.capabilities.fetch,
                    "enabled": st.enabled if st else spec.default_enabled,
                    "last_status": st.last_status if st else None,
                    "consecutive_failures": st.consecutive_failures if st else 0})
    return out
