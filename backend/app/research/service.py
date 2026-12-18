"""Research task execution: Postgres-backed queue with leases (SELECT ... FOR UPDATE SKIP LOCKED), bounded retries
with exponential backoff, restart recovery (expired leases), terminal states and a bounded trace per task.

Terminal statuses: succeeded (new evidence/changes), no_finding (ran, nothing verifiable), skipped (not
applicable / provider not configured), failed (attempts exhausted or a permanent error), cancelled (admin).
Workers never overlap on a task (lease + row lock); planning runs under an advisory try-lock.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from sqlalchemy import text

from app.crawler.logfmt import kv
from app.research import workflows
from app.research.config import ResearchSettings
from app.research.planner import plan

logger = logging.getLogger("app.research")

RESEARCH_PLAN_LOCK_KEY = 0x5349_5253_0016


@dataclass
class TaskRow:
    id: object
    kind: str
    brand_id: object
    event_id: object
    params: dict
    attempts: int


@dataclass
class CycleReport:
    status: str = "ok"
    recovered: int = 0
    planned: dict = field(default_factory=dict)
    ran: int = 0
    outcomes: dict = field(default_factory=dict)
    search: str = "disabled"

    def as_dict(self) -> dict:
        return dict(self.__dict__)


class ResearchService:
    def __init__(self, sessions, settings: ResearchSettings, *, search=None, fetcher=None, robots=None,
                 now=lambda: datetime.now(UTC), stop=None, agent_builder=None) -> None:
        self.sessions = sessions
        self.settings = settings
        self.search = search
        self.fetcher = fetcher
        self.robots = robots
        self.now = now
        self.stop = stop
        self.agent_builder = agent_builder  # brief -> DiscoveryAgent (optional local LLM), see research.agent

    # ------------------------------------------------------------------ queue mechanics
    def recover(self) -> int:
        """Expired leases (worker crashed/restarted mid-task): requeue, or fail once attempts are used up."""
        with self.sessions() as s, s.begin():
            rows = s.execute(text("""
                UPDATE research_tasks SET
                    status = CASE WHEN attempts >= :max THEN 'failed' ELSE 'queued' END,
                    error = CASE WHEN attempts >= :max THEN 'lease expired (worker stopped); attempts exhausted'
                                 ELSE 'lease expired (worker stopped); requeued' END,
                    finished_at = CASE WHEN attempts >= :max THEN now() ELSE NULL END,
                    lease_until = NULL, next_attempt_at = now()
                WHERE status = 'running' AND lease_until < now() RETURNING id
            """), {"max": self.settings.research_max_attempts}).all()
        if rows:
            logger.warning(kv("research.recovered", tasks=len(rows)))
        return len(rows)

    def claim(self) -> TaskRow | None:
        with self.sessions() as s, s.begin():
            r = s.execute(text("""
                UPDATE research_tasks SET status = 'running', attempts = attempts + 1, started_at = now(),
                    lease_until = now() + make_interval(secs => :lease), error = NULL
                WHERE id = (SELECT id FROM research_tasks WHERE status = 'queued' AND next_attempt_at <= now()
                            ORDER BY priority DESC, created_at, id LIMIT 1 FOR UPDATE SKIP LOCKED)
                RETURNING id, kind, brand_id, event_id, params, attempts
            """), {"lease": self.settings.research_lease_seconds}).first()
        return TaskRow(r.id, r.kind, r.brand_id, r.event_id, r.params or {}, r.attempts) if r else None

    def _finish(self, task: TaskRow, status: str, result: dict, error: str | None = None) -> None:
        with self.sessions() as s, s.begin():
            s.execute(text("""
                UPDATE research_tasks SET status = :st, result = CAST(:r AS jsonb), error = :err, finished_at = now(),
                    lease_until = NULL
                WHERE id = :id AND status = 'running'
            """), {"id": task.id, "st": status, "r": json.dumps(result, default=str)[:60_000] if result else "{}",
                   "err": (error or None) and error[:500]})

    def _retry(self, task: TaskRow, error: str, result: dict) -> str:
        if task.attempts >= self.settings.research_max_attempts:
            self._finish(task, "failed", result, f"{error} (attempts exhausted)")
            return "failed"
        delay = self.settings.research_retry_backoff_seconds * (2 ** (task.attempts - 1))
        with self.sessions() as s, s.begin():
            s.execute(text("""
                UPDATE research_tasks SET status = 'queued', error = :err, lease_until = NULL,
                    next_attempt_at = now() + make_interval(secs => :d), result = CAST(:r AS jsonb)
                WHERE id = :id AND status = 'running'
            """), {"id": task.id, "err": error[:500], "d": delay, "r": json.dumps(result, default=str)})
        return "retry"

    # ------------------------------------------------------------------ execution
    def run_task(self, task: TaskRow) -> str:
        st = self.settings
        ctx = workflows.Context(self.sessions, st, self.search, self.fetcher, self.robots, self.now(),
                                workflows.Budget(st.research_searches_per_task, st.research_fetches_per_task),
                                stop=self.stop)
        started = datetime.now(UTC)
        try:
            res = workflows.run_workflow(ctx, task)
            outcome, payload, error = res.status, {"summary": res.summary, **res.data}, None
            if outcome == "no_finding" and self.agent_builder is not None:
                outcome, payload = self._agent_followup(ctx, task, outcome, payload)
        except workflows.SearchMissing:
            outcome, payload, error = "skipped", {"summary": "search provider unavailable"}, None
        except workflows.Transient as exc:
            payload = {"summary": "provider failure", "trace": ctx.trace}
            return self._retry(task, str(exc), payload)
        except LookupError as exc:
            outcome, payload, error = "skipped", {"summary": str(exc)[:200]}, None
        except Exception as exc:  # noqa: BLE001: isolation; the task records the failure, the worker continues
            logger.exception(kv("research.task.crashed", task_id=task.id, kind=task.kind))
            return self._retry(task, f"{type(exc).__name__}", {"summary": "internal error", "trace": ctx.trace})
        payload["trace"] = ctx.trace
        payload["seconds"] = round((datetime.now(UTC) - started).total_seconds(), 1)
        payload["budget_left"] = {"searches": ctx.budget.searches, "fetches": ctx.budget.fetches}
        self._finish(task, outcome, payload, error)
        return outcome

    def _agent_followup(self, ctx, task, outcome: str, payload: dict) -> tuple[str, dict]:
        from app.agents.orchestrator import AgentBusy
        from app.research.agent import brief_for, run_agent_task

        if brief_for(task) is None:
            return outcome, payload
        try:
            stats = run_agent_task(self.agent_builder, ctx, task)
        except AgentBusy:
            payload["agent"] = "busy"
            return outcome, payload
        payload["agent"] = {k: v for k, v in stats.items() if k != "article_ids"}
        if stats.get("agent_run_id"):
            with self.sessions() as s, s.begin():
                s.execute(text("UPDATE research_tasks SET agent_run_id = CAST(:r AS uuid) WHERE id = :id"),
                          {"r": stats["agent_run_id"], "id": task.id})
        if stats.get("ingested"):
            payload["summary"] = f"agent found {stats['ingested']} new verifiable article(s)"
            payload["article_ids"] = stats.get("article_ids", [])
            return "succeeded", payload
        return outcome, payload

    def plan_if_due(self, *, force: bool = False) -> dict:
        engine = self.sessions.kw["bind"]
        with engine.connect() as lock_conn:
            if not lock_conn.scalar(text("SELECT pg_try_advisory_lock(:k)"), {"k": RESEARCH_PLAN_LOCK_KEY}):
                lock_conn.commit()
                return {"status": "busy"}
            lock_conn.commit()
            try:
                with self.sessions() as s, s.begin():
                    last = s.execute(text("SELECT value FROM pipeline_state WHERE key = 'research_last_plan'")).scalar()
                    last_at = datetime.fromisoformat(last["at"]) if last and last.get("at") else None
                    if not force and last_at and self.now() - last_at < timedelta(
                            seconds=self.settings.research_plan_interval_seconds):
                        return {"status": "not_due"}
                    report = plan(s, self.settings, self.now()).as_dict()
                    s.execute(text("""
                        INSERT INTO pipeline_state (key, value, updated_at) VALUES ('research_last_plan',
                            CAST(:v AS jsonb), now())
                        ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, updated_at = now()
                    """), {"v": json.dumps({**report, "at": self.now().isoformat()})})
                return {"status": "ok", **report}
            finally:
                lock_conn.execute(text("SELECT pg_advisory_unlock(:k)"), {"k": RESEARCH_PLAN_LOCK_KEY})
                lock_conn.commit()

    def run_cycle(self, *, force_plan: bool = False, max_tasks: int | None = None, plan: bool = True) -> CycleReport:
        report = CycleReport(search=getattr(self.search, "name", "disabled") if self.search else "disabled")
        report.recovered = self.recover()
        planned = self.plan_if_due(force=force_plan) if plan else {}
        report.planned = planned.get("planned", {}) if planned.get("status") == "ok" else {}
        limit = max_tasks or self.settings.research_tasks_per_cycle
        while report.ran < limit and not (self.stop is not None and self.stop.is_set()):
            task = self.claim()
            if task is None:
                break
            outcome = self.run_task(task)
            report.ran += 1
            report.outcomes[outcome] = report.outcomes.get(outcome, 0) + 1
        if report.ran or report.recovered or report.planned:
            logger.info(kv("research.cycle", ran=report.ran, recovered=report.recovered,
                           planned=sum(report.planned.values()), **report.outcomes))
        return report


def cancel_task(s, task_id, actor: str) -> bool:
    return bool(s.execute(text("""
        UPDATE research_tasks SET status = 'cancelled', finished_at = now(), lease_until = NULL,
            error = :e WHERE id = :id AND status = 'queued' RETURNING id
    """), {"id": task_id, "e": f"cancelled by {actor}"[:200]}).first())
