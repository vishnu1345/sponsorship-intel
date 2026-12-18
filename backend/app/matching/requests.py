"""Phase 15D: event-driven creator matching.

Onboarding and matching-relevant profile edits write a `creator_match_requests` row in the SAME transaction as the
change (so a request is never lost), coalesced to at most one pending row per creator: rapid edits only push
`not_before` forward (MATCHING_REQUEST_COALESCE_SECONDS) and count `edits`. The HTTP request never waits for
inference: the matching worker claims due requests between its scheduled runs, refreshes the creators' embeddings
and matches them against existing eligible events, under the same advisory lock as every other matching run.

Stale results cannot overwrite newer ones: all matching runs are serialized by the lock, and an edit made while a
request is running creates a new pending request that runs afterwards on the newer profile. A request whose
fingerprint no longer matches the profile when it finishes is recorded as superseded.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import uuid
from dataclasses import dataclass, field

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.crawler.logfmt import kv

logger = logging.getLogger("app.matching.requests")

MATCHING_REQUEST_FIELDS = ("categories", "keywords", "content_description", "audience_size", "niche_ids")


def coalesce_seconds() -> float:
    try:
        return min(300.0, max(0.0, float(os.environ.get("MATCHING_REQUEST_COALESCE_SECONDS", "10"))))
    except ValueError:
        return 10.0


def fingerprint_values(categories, keywords, content_description, audience_size, niche_ids) -> str:
    payload = {"categories": list(categories or []), "keywords": sorted(keywords or []),
               "content_description": (content_description or "").strip(), "audience_size": int(audience_size or 0),
               "niche_ids": sorted(str(n) for n in niche_ids or [])}
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()


def current_fingerprint(s: Session, creator_id) -> str | None:
    r = s.execute(text("""
        SELECT cp.categories, cp.keywords, cp.content_description, cp.audience_size,
               COALESCE((SELECT array_agg(cn.niche_id) FROM creator_niches cn WHERE cn.creator_profile_id = cp.id), '{}')
        FROM creator_profiles cp WHERE cp.id = :c"""), {"c": creator_id}).first()
    return fingerprint_values(*r) if r else None


def request_match(s: Session, creator_id, reason: str, fingerprint: str) -> None:
    """Caller commits (same transaction as the profile change)."""
    s.execute(text("""
        INSERT INTO creator_match_requests (id, creator_profile_id, reasons, profile_fingerprint, not_before)
        VALUES (:id, :c, ARRAY[:r], :fp, now() + make_interval(secs => :d))
        ON CONFLICT (creator_profile_id) WHERE status = 'pending' DO UPDATE SET
            reasons = (SELECT array_agg(DISTINCT x) FROM unnest(creator_match_requests.reasons || EXCLUDED.reasons) x),
            profile_fingerprint = EXCLUDED.profile_fingerprint, requested_at = now(),
            not_before = EXCLUDED.not_before, edits = creator_match_requests.edits + 1
    """), {"id": uuid.uuid4(), "c": creator_id, "r": reason, "fp": fingerprint, "d": coalesce_seconds()})


@dataclass
class RequestReport:
    recovered: int = 0
    claimed: int = 0
    done: int = 0
    superseded: int = 0
    retried: int = 0
    failed: int = 0
    run_id: str | None = None
    latencies_s: list[float] = field(default_factory=list)

    def as_dict(self) -> dict:
        return dict(self.__dict__)


def recover(s: Session) -> int:
    """Expired leases (worker stopped mid-run): back to pending, unless a newer pending request already exists
    (then this one is finished as superseded: the newer one covers it). Caller commits."""
    n = s.execute(text("""
        UPDATE creator_match_requests r SET status = 'done', finished_at = now(), lease_until = NULL,
            result = jsonb_build_object('superseded', true, 'recovered', true)
        WHERE r.status = 'running' AND r.lease_until < now() AND EXISTS (
            SELECT 1 FROM creator_match_requests p WHERE p.creator_profile_id = r.creator_profile_id
              AND p.status = 'pending') RETURNING r.id""")).all()
    m = s.execute(text("""
        UPDATE creator_match_requests SET status = 'pending', lease_until = NULL, not_before = now(),
            error = 'lease expired (worker stopped); requeued'
        WHERE status = 'running' AND lease_until < now() RETURNING id""")).all()
    return len(n) + len(m)


def claim(s: Session, batch: int, lease_seconds: int) -> list[tuple]:
    """Caller commits. Returns (request_id, creator_id, fingerprint, requested_at)."""
    return s.execute(text("""
        UPDATE creator_match_requests SET status = 'running', attempts = attempts + 1, started_at = now(),
            lease_until = now() + make_interval(secs => :lease), error = NULL
        WHERE id IN (SELECT r.id FROM creator_match_requests r JOIN creator_profiles cp ON cp.id = r.creator_profile_id
                     WHERE r.status = 'pending' AND r.not_before <= now()
                     ORDER BY r.not_before, r.id LIMIT :n FOR UPDATE OF r SKIP LOCKED)
        RETURNING id, creator_profile_id, profile_fingerprint, requested_at, attempts
    """), {"n": batch, "lease": lease_seconds}).all()


def process_due(engine, sessions, service, settings, lock_key: int) -> RequestReport:
    """Run due requests as ONE creator-scoped matching run under the shared matching advisory lock. Returns
    without claiming anything when another matching run holds the lock (requests stay pending)."""
    report = RequestReport()
    with sessions() as s, s.begin():
        report.recovered = recover(s)
        due = s.execute(text("SELECT count(*) FROM creator_match_requests WHERE status = 'pending' "
                             "AND not_before <= now()")).scalar_one()
    if not due:
        return report
    with engine.connect() as conn:
        if not conn.scalar(text("SELECT pg_try_advisory_lock(:k)"), {"k": lock_key}):
            conn.rollback()
            return report
        conn.commit()
        try:
            with sessions() as s, s.begin():
                rows = claim(s, settings.matching_request_batch, settings.matching_request_lease_seconds)
            report.claimed = len(rows)
            if not rows:
                return report
            creator_ids = list(dict.fromkeys(r[1] for r in rows))
            try:
                run = service.run(trigger="creator", creator_ids=creator_ids)
                status, error = run.status, "; ".join(run.errors[:2]) or None
                counts = run.counts()
                report.run_id = str(run.run_id) if run.run_id else None
            except Exception as exc:  # noqa: BLE001: the requests record the failure; the worker continues
                status, error, counts = "failed", type(exc).__name__, {}
            _finish(sessions, rows, status, error, counts, report, settings)
        finally:
            conn.execute(text("SELECT pg_advisory_unlock(:k)"), {"k": lock_key})
            conn.commit()
    logger.info(kv("matching.requests", claimed=report.claimed, done=report.done, superseded=report.superseded,
                   retried=report.retried, failed=report.failed, recovered=report.recovered,
                   max_latency_s=max(report.latencies_s, default=0)))
    return report


def _finish(sessions, rows, status, error, counts, report: RequestReport, settings) -> None:
    with sessions() as s, s.begin():
        for rid, cid, fp, requested_at, attempts in rows:
            if status == "failed":
                newer = s.execute(text("SELECT 1 FROM creator_match_requests WHERE creator_profile_id = :c "
                                       "AND status = 'pending'"), {"c": cid}).first()
                if newer or attempts >= settings.matching_request_max_attempts:
                    s.execute(text("""UPDATE creator_match_requests SET status = 'failed', finished_at = now(),
                        lease_until = NULL, error = :e, result = CAST(:r AS jsonb) WHERE id = :id"""),
                              {"id": rid, "e": (error or "failed")[:300],
                               "r": json.dumps({"superseded": bool(newer)})})
                    report.failed += 1
                else:
                    s.execute(text("""UPDATE creator_match_requests SET status = 'pending', lease_until = NULL,
                        error = :e, not_before = now() + make_interval(secs => :d) WHERE id = :id"""),
                              {"id": rid, "e": (error or "failed")[:300],
                               "d": settings.matching_request_retry_seconds * 2 ** (attempts - 1)})
                    report.retried += 1
                continue
            superseded = current_fingerprint(s, cid) != fp
            r = s.execute(text("""UPDATE creator_match_requests SET status = 'done', finished_at = now(),
                lease_until = NULL, error = :e, matching_run_id = CAST(:run AS uuid), result = CAST(:r AS jsonb)
                WHERE id = :id RETURNING extract(epoch FROM finished_at - requested_at)"""),
                          {"id": rid, "e": error and error[:300], "run": report.run_id,
                           "r": json.dumps({"run_status": status, "superseded": superseded,
                                            **{k: counts.get(k) for k in ("leads_created", "leads_updated",
                                                                         "leads_withdrawn", "embeddings_generated")}})}
                          ).scalar_one()
            report.superseded += superseded
            report.done += 1
            report.latencies_s.append(round(float(r), 2))
