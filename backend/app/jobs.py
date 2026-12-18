"""Manual administrator jobs on PostgreSQL (Phase 14): no broker, no shell. Kinds: `crawl` (one RSS crawl cycle, executed by
the rss-worker loop) and `rescore` (one lead re-scoring run, executed by the matching-worker loop).

* Enqueue returns at once with a job id. A partial unique index allows ONE queued-or-running job per kind: duplicates get
  409 with the active job's id (also the concurrency limit).
* Workers claim with FOR UPDATE SKIP LOCKED and a claim token; they run jobs inside their normal loop, serialized with the
  scheduled cycle by the same single loop and the existing advisory locks, so a manual and a scheduled run cannot overlap.
* A `running` job older than `JOB_STALE_SECONDS` (worker died) is failed with `worker_interrupted`, freeing the slot.
* Results are counts only; errors are a fixed code plus a sanitized, truncated message (never raw exceptions/URLs/secrets)."""

from __future__ import annotations

import re
import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import select, text, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models import ADMIN_JOB_KINDS, AdminJob

STALE_SECONDS = 1800
ERROR_CODES = {
    "worker_interrupted": "The worker stopped while running this job.",
    "busy": "Another run of the same kind was already in progress outside the job queue.",
    "run_failed": "The run finished with a failure.",
    "internal_error": "The job failed unexpectedly.",
}
_SECRETISH = re.compile(r"(?i)(password|secret|token|api[_-]?key|authorization)\S*\s*[=:]\s*\S+|postgres(?:ql)?://\S+|https?://\S+")


def sanitize(message: str | None, limit: int = 300) -> str | None:
    if not message:
        return None
    return _SECRETISH.sub("[removed]", " ".join(message.split()))[:limit]


class ActiveJob(Exception):
    def __init__(self, job_id: uuid.UUID) -> None:
        super().__init__("active job exists")
        self.job_id = job_id


def recover_stale(db: Session, kind: str | None = None, now: datetime | None = None, stale_seconds: int = STALE_SECONDS) -> int:
    now = now or datetime.now(UTC)
    q = (update(AdminJob).where(AdminJob.status == "running", AdminJob.started_at < now - timedelta(seconds=stale_seconds))
         .values(status="failed", finished_at=now, error_code="worker_interrupted", error_message=ERROR_CODES["worker_interrupted"],
                 claim_token=None))
    if kind:
        q = q.where(AdminJob.kind == kind)
    n = db.execute(q).rowcount or 0
    db.commit()
    return n


def enqueue(db: Session, kind: str, params: dict, requested_by: uuid.UUID | None) -> AdminJob:
    assert kind in ADMIN_JOB_KINDS
    recover_stale(db, kind)
    job = AdminJob(kind=kind, params=params, requested_by=requested_by, status="queued")
    db.add(job)
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        active = db.scalar(select(AdminJob.id).where(AdminJob.kind == kind, AdminJob.status.in_(("queued", "running"))))
        raise ActiveJob(active) from None
    return job


def claim_next(db: Session, kind: str) -> AdminJob | None:
    """Atomically claim the oldest queued job of this kind (used by the worker loops)."""
    recover_stale(db, kind)
    job = db.scalar(select(AdminJob).where(AdminJob.kind == kind, AdminJob.status == "queued")
                    .order_by(AdminJob.created_at).limit(1).with_for_update(skip_locked=True))
    if job is None:
        db.rollback()
        return None
    job.status, job.started_at, job.claim_token = "running", datetime.now(UTC), uuid.uuid4()
    db.commit()
    return job


def finish(db: Session, job_id: uuid.UUID, token: uuid.UUID, *, result: dict | None = None, error_code: str | None = None,
           error_message: str | None = None) -> bool:
    """Only the claimant (matching token, still running) can finish a job."""
    ok = error_code is None
    n = db.execute(update(AdminJob).where(AdminJob.id == job_id, AdminJob.claim_token == token, AdminJob.status == "running")
                   .values(status="succeeded" if ok else "failed", finished_at=datetime.now(UTC), result=result,
                           error_code=error_code,
                           error_message=sanitize(error_message) or (ERROR_CODES.get(error_code or "") if error_code else None),
                           claim_token=None)).rowcount
    db.commit()
    return bool(n)


def job_out(j: AdminJob) -> dict:
    return {"id": str(j.id), "kind": j.kind, "status": j.status, "params": j.params, "result": j.result,
            "error_code": j.error_code, "error_message": j.error_message,
            "created_at": j.created_at.isoformat(), "started_at": j.started_at.isoformat() if j.started_at else None,
            "finished_at": j.finished_at.isoformat() if j.finished_at else None,
            "duration_seconds": round((j.finished_at - j.started_at).total_seconds(), 1) if j.finished_at and j.started_at else None}


def run_pending(session_factory, kind: str, runner) -> int:
    """Worker side: claim and run queued jobs of one kind. `runner(job) -> (result|None, error_code|None, message|None)`."""
    done = 0
    while True:
        with session_factory() as db:
            job = claim_next(db, kind)
            if job is None:
                return done
            jid, token, params = job.id, job.claim_token, dict(job.params)
        try:
            result, code, message = runner(params)
        except Exception as exc:  # noqa: BLE001: a failing job must not kill the worker loop
            result, code, message = None, "internal_error", type(exc).__name__
        with session_factory() as db:
            finish(db, jid, token, result=result, error_code=code, error_message=message)
        done += 1


def poll_seconds() -> float:
    import os
    try:
        return min(60.0, max(1.0, float(os.environ.get("JOB_POLL_SECONDS", "5"))))
    except ValueError:
        return 5.0


def wait_and_run(stop, interval: float, session_factory, kind: str | dict, runner=None, tick=None) -> None:
    """Replaces the worker's plain `stop.wait(interval)`: sleeps in short slices (still interruptible by shutdown) and
    runs any queued admin job of this kind between slices. The scheduled cycle therefore never overlaps a manual job.
    `kind` may be a {kind: runner} mapping when one worker serves several job kinds."""
    import time
    runners = kind if isinstance(kind, dict) else {kind: runner}
    deadline = time.monotonic() + interval
    poll = poll_seconds()
    while not stop.is_set():
        for job_kind, job_runner in runners.items():
            try:
                run_pending(session_factory, job_kind, job_runner)
            except Exception:  # noqa: BLE001: database briefly unavailable; retry next slice
                pass
        if tick is not None:  # Phase 15D: other short, idempotent work between slices (e.g. creator match requests)
            try:
                tick()
            except Exception:  # noqa: BLE001: retried next slice
                import logging
                logging.getLogger("app.jobs").exception("worker tick failed")
        remaining = deadline - time.monotonic()
        if remaining <= 0 or stop.wait(min(poll, remaining)):
            return
