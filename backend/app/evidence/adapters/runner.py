"""Adapter runner: the only place that executes adapters. Per run it (1) checks the kill switches, enabled flag, back-off
and daily quota, (2) takes a lease on the adapter's state row (one runner per adapter; stale leases expire), (3) processes
each discovered item in its own transaction so one failure never blocks the rest, advancing the checkpoint only after the
item is persisted (restart-safe, idempotent), and (4) records metrics in `adapter_runs`. Retries of transient fetch
failures live in the gateway/fetcher; a failed run backs the adapter off exponentially (capped at 6 h)."""

from __future__ import annotations

import logging
import signal
import threading
import time
import uuid
from contextlib import contextmanager
from copy import deepcopy
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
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
    metrics: dict[str, Any] = field(default_factory=lambda: {
        "discovered": 0, "fetched": 0, "evidence_created": 0, "evidence_seen_again": 0, "evidence_revised": 0,
        "signals_recorded": 0, "candidates_rejected": 0, "item_errors": 0, "requests": 0})


def _sanitize(exc: BaseException) -> str:
    return type(exc).__name__


class RuntimeExceeded(QuotaExceeded):
    pass


@contextmanager
def _runtime_limit(seconds: int | None):
    """Interrupt blocking I/O in the POSIX CLI/worker. Keep bookkeeping outside the timer."""
    if seconds is None:
        yield
        return
    def timeout(_signum, _frame):
        raise RuntimeExceeded

    if threading.current_thread() is not threading.main_thread() or signal.getitimer(signal.ITIMER_REAL)[0]:
        raise RuntimeError("a runtime-limited adapter requires a dedicated main thread")
    previous = signal.signal(signal.SIGALRM, timeout)
    signal.setitimer(signal.ITIMER_REAL, seconds)
    try:
        yield
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, previous)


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
                s.execute(insert(AdapterState).values(adapter_key=spec.key, enabled=spec.default_enabled,
                          disabled_reason=None if spec.default_enabled else "new adapters start disabled")
                          .on_conflict_do_nothing())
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
            if st.lease_until:
                for stale in s.scalars(select(AdapterRun).where(
                    AdapterRun.adapter_key == spec.key, AdapterRun.status == "running"
                )):
                    stale.status, stale.finished_at, stale.error = "failed", now, "lease_expired"
            st.lease_until = now + timedelta(seconds=max(
                self.settings.adapter_lease_seconds, (spec.quota.max_runtime_seconds or 0) + 60
            ))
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
        caps = [cap for cap in (remaining, spec.quota.max_requests_per_run) if cap is not None]
        ctx = AdapterContext(spec=spec, gateway=None, now=self.now, checkpoint=checkpoint)
        last_error = None
        try:
            with _runtime_limit(spec.quota.max_runtime_seconds):
                ctx.gateway = self.gateway_factory(spec, max_requests=min(caps) if caps else None)
                if getattr(ctx.gateway, "count_http_attempts", False):
                    ctx.gateway.on_request = lambda: self._charge_request(spec, run_id)
                items = iter(adapter.discover(ctx))
                while not self.stop.is_set() and report.metrics["discovered"] < spec.quota.max_items_per_run:
                    item = next(items, None)
                    if item is None:
                        break
                    report.metrics["discovered"] += 1
                    try:
                        self._process(adapter, ctx, item, run_id, report)
                    except QuotaExceeded:
                        raise
                    except Exception as exc:  # per-item isolation
                        if self._expected_failure(adapter, ctx, item, exc, run_id):
                            report.metrics["expected_failures"] = report.metrics.get("expected_failures", 0) + 1
                            continue
                        report.metrics["item_errors"] += 1
                        last_error = _sanitize(exc)
                        logger.warning("adapter.item_failed adapter=%s error=%s", spec.key, type(exc).__name__)
        except RuntimeExceeded:
            report.reason = "runtime_exhausted"
        except QuotaExceeded:
            report.reason = "quota_exhausted"
        except Exception as exc:
            report.metrics["item_errors"] += 1
            last_error = _sanitize(exc)
        report.metrics["requests"] = getattr(ctx.gateway, "requests", 0)
        report.metrics.update(ctx.state.get("metrics", {}))
        errors = report.metrics["item_errors"] + report.metrics.get("search_errors", 0)
        done = report.metrics["discovered"] - report.metrics["item_errors"] - report.metrics.get("expected_failures", 0)
        report.status = ("failed" if errors and done <= 0 and not report.metrics.get("searches")
                         else "partial" if errors else "success")
        self._finish(spec, run_id, report, ctx.checkpoint, last_error or ctx.state.get("error"),
                     charge_at_finish=not getattr(ctx.gateway, "count_http_attempts", False))
        return report

    def _owned_state(self, session, key, run_id):
        st = session.get(AdapterState, key, with_for_update=True)
        run = session.get(AdapterRun, run_id)
        if run.status != "running":
            raise QuotaExceeded("adapter lease expired")
        return st, run

    def _charge_request(self, spec, run_id) -> None:
        with self.sessions() as s, s.begin():
            state, _ = self._owned_state(s, spec.key, run_id)
            if spec.quota.max_requests_per_day is not None and state.quota_used >= spec.quota.max_requests_per_day:
                raise QuotaExceeded(spec.key)
            state.quota_used += 1

    def _expected_failure(self, adapter: SourceAdapter, ctx, item, exc: BaseException, run_id) -> bool:
        try:
            with self.sessions() as s, s.begin():
                st, _ = self._owned_state(s, ctx.spec.key, run_id)
                handled = bool(adapter.handle_failure(s, ctx, item, exc))
                if handled:
                    st.checkpoint = deepcopy(ctx.checkpoint)
                return handled
        except QuotaExceeded:
            raise
        except Exception:
            return False

    # --- per item ---------------------------------------------------------------------------------------------

    def _process(self, adapter: SourceAdapter, ctx: AdapterContext, item, run_id, report: RunReport):
        raw = adapter.fetch(ctx, item)
        report.metrics["fetched"] += 1
        draft = adapter.normalize(raw)
        if draft is None:
            with self.sessions() as s, s.begin():
                st, _ = self._owned_state(s, ctx.spec.key, run_id)
                if not adapter.persist_observation(s, ctx, item, raw, report.metrics):
                    raise ValueError("adapter did not handle observation")
                st.checkpoint = deepcopy(ctx.checkpoint)
            return
        candidates = adapter.extract(draft) if adapter.spec.capabilities.extract_signals else []
        kept, problems = adapter.validate(draft, candidates)
        report.metrics["candidates_rejected"] += len(problems)
        with self.sessions() as s, s.begin():
            st, _ = self._owned_state(s, ctx.spec.key, run_id)
            res = ingest_evidence(s, draft, settings=self.settings, now=self.now())
            report.metrics[{"created": "evidence_created", "observed_again": "evidence_seen_again",
                            "revised": "evidence_revised"}[res.outcome]] += 1
            sigs = []
            for c in adapter.prepare_candidates(s, ctx, draft, res.evidence, kept):
                sigs.append(record_signal(s, SignalDraft(
                    signal_type=c.signal_type, subject_name=c.subject_name, subject_domain=c.subject_domain,
                    country=c.country, categories=c.categories, topic_key=c.topic_key, platform=c.platform,
                    compensation_type=c.compensation_type, compensation_basis=c.compensation_basis,
                    compensation_quote=c.compensation_quote,
                    effective_at=c.effective_at, expires_at=c.expires_at, requirements=c.requirements,
                    requirements_quote=c.requirements_quote, summary=c.summary, is_synthetic=draft.is_synthetic,
                    evidence=[EvidenceLink(res.evidence.id, c.role, c.quote)], reasons=c.reasons),
                    settings=self.settings, now=self.now()))
                report.metrics["signals_recorded"] += 1
            adapter.after_persist(s, ctx, draft, res.evidence, sigs)
            new_checkpoint = adapter.advance_checkpoint(ctx.checkpoint, item, draft)
            st.checkpoint = deepcopy(new_checkpoint)
        ctx.checkpoint = new_checkpoint

    # --- bookkeeping ------------------------------------------------------------------------------------------

    def _record_skip(self, key: str, reason: str) -> None:
        with self.sessions() as s, s.begin():
            s.add(AdapterRun(adapter_key=key, status="skipped", started_at=self.now(), finished_at=self.now(),
                             error=reason))

    def _finish(self, spec, run_id, report: RunReport, checkpoint, error: str | None, *, charge_at_finish: bool) -> None:
        now = self.now()
        with self.sessions() as s, s.begin():
            st = s.get(AdapterState, spec.key, with_for_update=True)
            run = s.get(AdapterRun, run_id)
            if run.status != "running":
                return
            st.lease_until, st.last_run_at, st.last_status = None, now, report.status
            if charge_at_finish:
                st.quota_used += report.metrics["requests"]
            if report.status == "failed":
                st.consecutive_failures += 1
                delay = min(spec.retry.run_failure_backoff_seconds * 2 ** (st.consecutive_failures - 1),
                            MAX_FAILURE_BACKOFF_SECONDS)
                st.next_attempt_at = now + timedelta(seconds=delay)
            else:
                st.consecutive_failures, st.next_attempt_at = 0, None
            run.status, run.finished_at, run.metrics = report.status, now, report.metrics
            st.checkpoint = checkpoint  # also saves adapter-level bookkeeping (e.g. query coverage) when no item was persisted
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
