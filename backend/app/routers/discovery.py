"""Discovery agent inspection: INTERNAL, admin only, read-only.

Candidates are unverified research output awaiting human review. They are never shown to
creators and never published; review decisions are made with the CLI (app.agents.review)."""

import uuid
from typing import Annotated, Literal

from fastapi import APIRouter, HTTPException, Query, status

from app.admin import AdminOnly
from app.agents import inspect
from app.deps import DbSession

router = APIRouter(tags=["discovery (admin)"], dependencies=[AdminOnly])

CandidateStatus = Literal["pending_review", "accepted", "rejected", "duplicate", "routed",
                          "corroborated", "not_corroborated"]
Limit = Annotated[int, Query(ge=1, le=100)]
Offset = Annotated[int, Query(ge=0, le=100_000)]


@router.get("/discovery/candidates")
def list_candidates(db: DbSession, status_filter: Annotated[CandidateStatus | None, Query(alias="status")] = None,
                    limit: Limit = 20, offset: Offset = 0) -> dict:
    items, total = inspect.list_candidates(db, status_filter, limit, offset)
    return {"items": items, "total": total, "limit": limit, "offset": offset}


@router.get("/discovery/candidates/{candidate_id}")
def get_candidate(candidate_id: uuid.UUID, db: DbSession) -> dict:
    found = inspect.get_candidate(db, candidate_id)
    if found is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Candidate not found")
    return found


@router.get("/agent-runs")
def list_runs(db: DbSession, limit: Limit = 20, offset: Offset = 0) -> dict:
    items, total = inspect.list_runs(db, limit, offset)
    return {"items": items, "total": total, "limit": limit, "offset": offset}


@router.get("/agent-runs/{run_id}")
def get_run(run_id: uuid.UUID, db: DbSession) -> dict:
    found = inspect.get_run(db, run_id)
    if found is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Agent run not found")
    return found
