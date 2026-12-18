"""Administrator console API (Phase 14), session-authenticated. Every route depends on `AdminUser` / `AdminWrite`
(server-checked `users.is_admin`; writes also need a trusted Origin and CSRF token), so protection never relies on the
frontend. Brand/source writes REUSE the Phase 4 handlers (same validation, conflict and provenance rules); the shared
X-Admin-API-Key routes remain for scripts and are not used by the browser.

    GET  /admin/overview                        counts + active jobs
    GET  /admin/brands, GET /admin/brands/{id}  search (q), include_inactive, pagination
    POST /admin/brands, PATCH /admin/brands/{id}
    GET  /admin/sources, GET /admin/sources/{id}   search, filters, latest crawl status
    POST /admin/sources, PATCH /admin/sources/{id}
    POST /admin/jobs {kind: crawl|rescore, force?}  202 + job id; 409 when one is already queued/running
    GET  /admin/jobs, GET /admin/jobs/{id}      status, timestamps, counts, sanitized error
    GET  /admin/audit                           recent audited actions
    GET  /admin/brand-discovery                 Phase 15A pipeline summary (candidate states, links, last cycle)
    GET  /admin/brand-discovery/candidates      filter by status / q; reasons, scores, verification states
    GET  /admin/brand-discovery/candidates/{id} evidence mentions, decision log, enrichments
    POST /admin/brand-discovery/candidates/{id}/actions {action: reconsider|reject}   audited override
    GET  /admin/signals                         Phase 15B summary: signals by type/strength/role, event eligibility
                                                states, pending reasons, identity conflicts, errors, lead counts
    GET  /admin/signals/events                  filter by status / signal_type / review_source / q
    GET  /admin/signals/events/{id}             evidence (quotes, roles, methods), decision log, lead counts
    POST /admin/signals/events/{id}/actions {action: accept|reject|reconsider, signal_type?, notes?}   audited
    GET  /admin/research                        Phase 15C: task counts by kind/status, last plan, 7-day outcomes,
                                                k-anonymous category demand
    GET  /admin/research/tasks, GET /admin/research/tasks/{id}   outcomes, bounded tool trace, ingested articles,
                                                agent run counters (never page text or model rationale)
    POST /admin/research/tasks {kind, brand_id?, event_id?, category?, query?}   investigation request, audited
    POST /admin/research/tasks/{id}/cancel      queued tasks only, audited
    GET  /admin/source-health                   per-source crawl state, errors, rate limits, full-text coverage,
                                                research proposals
    GET  /admin/pipeline-health                 provider status, creator match queue/latency, research fairness
    GET  /admin/identity/duplicates             suspected duplicate brands with basis; GET /admin/identity/merges
    POST /admin/identity/merge {source_brand_id, target_brand_id, notes?}   audited consolidation (no deletion)
"""

from __future__ import annotations

import uuid
from typing import Annotated, Literal

from fastapi import APIRouter, HTTPException, Query, Response, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, or_, select

from app import audit, jobs
from app.admin import RegistryViewer
from app.admin_auth import AdminUser, AdminWrite
from app.deps import DbSession
from app.models import (
    ADMIN_JOB_KINDS, AdminAuditLog, AdminJob, Brand, CrawlRun, Source, SourceCrawlState, User,
)
from app.registry_schemas import BrandCreate, BrandUpdate, Page, SourceCreate, SourceType, SourceUpdate
from app.registry_service import source_out
from app.routers import brands as brands_api
from app.routers import sources as sources_api
from app.routers.registry_common import DEFAULT_PAGE, DEFAULT_SIZE, PageParam, PageSizeParam

router = APIRouter(prefix="/admin", tags=["admin"])
_ADMIN_VIEW = RegistryViewer(is_admin=True, user=None)


def _like(v: str) -> str:
    return "%" + v.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


@router.get("/overview")
def overview(admin: AdminUser, db: DbSession) -> dict:
    count = lambda model, *w: db.scalar(select(func.count()).select_from(model).where(*w)) or 0  # noqa: E731
    active = db.scalars(select(AdminJob).where(AdminJob.status.in_(("queued", "running")))).all()
    return {"brands": {"total": count(Brand), "active": count(Brand, Brand.is_active.is_(True))},
            "sources": {"total": count(Source), "active": count(Source, Source.is_active.is_(True))},
            # Phase 15D: genuine accounts only; synthetic/test accounts are reported separately
            "creators": count(User, User.is_active.is_(True), User.is_synthetic.is_(False)),
            "synthetic_accounts": count(User, User.is_synthetic.is_(True)),
            "administrators": count(User, User.is_admin.is_(True)),
            "active_jobs": [jobs.job_out(j) for j in active]}


# -------------------------------------------------------------------------------------------------- brands
@router.get("/brands")
def list_brands(admin: AdminUser, db: DbSession, page: PageParam = DEFAULT_PAGE, page_size: PageSizeParam = DEFAULT_SIZE,
                q: Annotated[str | None, Query(max_length=100)] = None, industry: Annotated[str | None, Query(max_length=64)] = None,
                include_inactive: bool = True):
    return brands_api.list_brands(_ADMIN_VIEW, db, page, page_size, q, industry, None, include_inactive)


@router.get("/brands/{brand_id}")
def get_brand(brand_id: uuid.UUID, admin: AdminUser, db: DbSession):
    return brands_api.get_brand(brand_id, _ADMIN_VIEW, db)


@router.post("/brands", status_code=status.HTTP_201_CREATED)
def create_brand(body: BrandCreate, admin: AdminWrite, db: DbSession):
    out = brands_api.create_brand(body, db)
    audit.record(db, admin, "brand.create", "brand", out.id, {"is_active": out.is_active})
    db.commit()
    return out


@router.patch("/brands/{brand_id}")
def update_brand(brand_id: uuid.UUID, body: BrandUpdate, admin: AdminWrite, db: DbSession):
    out = brands_api.update_brand(brand_id, body, db)
    audit.record(db, admin, "brand.update", "brand", brand_id, {"fields": sorted(body.model_fields_set)})
    db.commit()
    return out


# ------------------------------------------------------------------------------------------------- sources
def _source_row(db, s: Source) -> dict:
    out = source_out(s).model_dump(mode="json")
    st = db.get(SourceCrawlState, s.id)
    run = db.scalar(select(CrawlRun).where(CrawlRun.source_id == s.id).order_by(CrawlRun.started_at.desc()).limit(1))
    out["crawl"] = {
        "last_attempted_at": st.last_attempted_at.isoformat() if st and st.last_attempted_at else None,
        "last_successful_at": st.last_successful_at.isoformat() if st and st.last_successful_at else None,
        "consecutive_failures": st.consecutive_failures if st else 0,
        "last_run_status": run.status if run else None,
        "last_run_articles_inserted": run.articles_inserted if run else None,
        "last_run_error": jobs.sanitize(run.error_message) if run and run.error_message else None,
    }
    return out


@router.get("/sources")
def list_sources(admin: AdminUser, db: DbSession, page: PageParam = DEFAULT_PAGE, page_size: PageSizeParam = DEFAULT_SIZE,
                 q: Annotated[str | None, Query(max_length=100)] = None, source_type: SourceType | None = None,
                 is_active: bool | None = None, failing: bool | None = None) -> dict:
    cond = []
    if q and (needle := q.strip()):
        cond.append(or_(Source.name.ilike(_like(needle), escape="\\"), Source.normalized_source_url.ilike(_like(needle.lower()), escape="\\")))
    if source_type is not None:
        cond.append(Source.source_type == source_type)
    if is_active is not None:
        cond.append(Source.is_active.is_(is_active))
    if failing:
        cond.append(Source.id.in_(select(SourceCrawlState.source_id).where(SourceCrawlState.consecutive_failures > 0)))
    total = db.scalar(select(func.count()).select_from(Source).where(*cond)) or 0
    rows = db.scalars(select(Source).where(*cond).order_by(Source.priority.desc(), Source.name, Source.id)
                      .offset((page - 1) * page_size).limit(page_size)).all()
    return {"items": [_source_row(db, s) for s in rows], "total": total, "page": page, "page_size": page_size}


@router.get("/sources/{source_id}")
def get_source(source_id: uuid.UUID, admin: AdminUser, db: DbSession) -> dict:
    s = db.get(Source, source_id)
    if s is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Source not found")
    return _source_row(db, s)


@router.post("/sources", status_code=status.HTTP_201_CREATED)
def create_source(body: SourceCreate, admin: AdminWrite, db: DbSession) -> dict:
    out = sources_api.create_source(body, db)
    audit.record(db, admin, "source.create", "source", out.id, {"is_active": out.is_active})
    db.commit()
    return _source_row(db, db.get(Source, out.id))


@router.patch("/sources/{source_id}")
def update_source(source_id: uuid.UUID, body: SourceUpdate, admin: AdminWrite, db: DbSession) -> dict:
    out = sources_api.update_source(source_id, body, db)
    audit.record(db, admin, "source.update", "source", source_id, {"fields": sorted(body.model_fields_set)})
    db.commit()
    return _source_row(db, db.get(Source, out.id))


# ----------------------------------------------------------------------------------------------------- jobs
class JobIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal[*ADMIN_JOB_KINDS]
    force: bool = False  # crawl only: ignore per-source minimum intervals/backoff (use sparingly)
    reconsider: bool = False  # brand_discovery only: re-evaluate every unresolved candidate
    reclassify: bool = False  # event_signals only: re-classify every (article, brand) pair


@router.post("/jobs", status_code=status.HTTP_202_ACCEPTED)
def create_job(body: JobIn, admin: AdminWrite, db: DbSession, response: Response) -> dict:
    """Queues a job and returns at once; a worker picks it up within a few seconds. One active job per kind."""
    if body.force and body.kind != "crawl":
        raise HTTPException(422, detail="force applies to crawl jobs only")
    if body.reconsider and body.kind != "brand_discovery":
        raise HTTPException(422, detail="reconsider applies to brand_discovery jobs only")
    if body.reclassify and body.kind != "event_signals":
        raise HTTPException(422, detail="reclassify applies to event_signals jobs only")
    params = {"force": True} if body.force else ({"reconsider": True} if body.reconsider else
                                                  ({"reclassify": True} if body.reclassify else {}))
    try:
        job = jobs.enqueue(db, body.kind, params, admin.id)
    except jobs.ActiveJob as e:
        raise HTTPException(status.HTTP_409_CONFLICT, detail={"code": "job_already_active", "job_id": str(e.job_id),
                            "message": f"A {body.kind} job is already queued or running."}) from None
    audit.record(db, admin, "job.create", "job", job.id, {"kind": body.kind, "force": body.force,
                                                          "reconsider": body.reconsider,
                                                          "reclassify": body.reclassify})
    db.commit()
    response.headers["Location"] = f"/admin/jobs/{job.id}"
    return jobs.job_out(job)


@router.get("/jobs")
def list_jobs(admin: AdminUser, db: DbSession, page: PageParam = DEFAULT_PAGE,
              page_size: Annotated[int, Query(ge=1, le=50)] = 10, kind: Literal[*ADMIN_JOB_KINDS] | None = None) -> dict:
    jobs.recover_stale(db)
    cond = [AdminJob.kind == kind] if kind else []
    total = db.scalar(select(func.count()).select_from(AdminJob).where(*cond)) or 0
    rows = db.scalars(select(AdminJob).where(*cond).order_by(AdminJob.created_at.desc(), AdminJob.id)
                      .offset((page - 1) * page_size).limit(page_size)).all()
    return {"items": [jobs.job_out(j) for j in rows], "total": total, "page": page, "page_size": page_size}


@router.get("/jobs/{job_id}")
def get_job(job_id: uuid.UUID, admin: AdminUser, db: DbSession) -> dict:
    jobs.recover_stale(db)
    j = db.get(AdminJob, job_id)
    if j is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Job not found")
    return jobs.job_out(j)


@router.get("/audit")
def list_audit(admin: AdminUser, db: DbSession, page: PageParam = DEFAULT_PAGE,
               page_size: Annotated[int, Query(ge=1, le=50)] = 20) -> dict:
    total = db.scalar(select(func.count()).select_from(AdminAuditLog)) or 0
    rows = db.scalars(select(AdminAuditLog).order_by(AdminAuditLog.created_at.desc(), AdminAuditLog.id)
                      .offset((page - 1) * page_size).limit(page_size)).all()
    return {"items": [{"id": str(r.id), "actor": r.actor_label, "action": r.action, "target_type": r.target_type,
                       "target_id": r.target_id, "details": r.details, "created_at": r.created_at.isoformat()} for r in rows],
            "total": total, "page": page, "page_size": page_size}


# ------------------------------------------------------------------------------------- brand discovery (15A)
CandidateStatus = Literal["pending", "uncertain", "rejected", "ambiguous", "registered", "matched_existing"]


@router.get("/brand-discovery")
def brand_discovery_summary(admin: AdminUser, db: DbSession) -> dict:
    from app.brand_discovery import views
    from app.brand_discovery.config import get_brand_discovery_settings

    try:
        policy = get_brand_discovery_settings().policy.as_dict()
    except Exception:  # noqa: BLE001: settings are the worker's; the API still reports data without them
        policy = None
    return {**views.summary(db), "policy": policy}


@router.get("/brand-discovery/candidates")
def brand_discovery_candidates(admin: AdminUser, db: DbSession, page: PageParam = DEFAULT_PAGE,
                               page_size: Annotated[int, Query(ge=1, le=100)] = 25,
                               status_filter: Annotated[CandidateStatus | None, Query(alias="status")] = None,
                               q: Annotated[str | None, Query(max_length=100)] = None) -> dict:
    from app.brand_discovery import views

    items, total = views.list_candidates(db, status=status_filter, q=q.strip() or None if q else None,
                                         limit=page_size, offset=(page - 1) * page_size)
    return {"items": items, "total": total, "page": page, "page_size": page_size}


@router.get("/brand-discovery/candidates/{candidate_id}")
def brand_discovery_candidate(candidate_id: uuid.UUID, admin: AdminUser, db: DbSession) -> dict:
    from app.brand_discovery import views

    detail = views.candidate_detail(db, candidate_id)
    if detail is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Candidate not found")
    return detail


class CandidateActionIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal["reconsider", "reject"]


@router.post("/brand-discovery/candidates/{candidate_id}/actions")
def brand_discovery_candidate_action(candidate_id: uuid.UUID, body: CandidateActionIn, admin: AdminWrite,
                                     db: DbSession) -> dict:
    """Optional override (routine processing needs none). Does not touch brands: deactivate a registered brand in the
    brand console. Audited."""
    from app.brand_discovery import views
    from app.brand_discovery.config import get_brand_discovery_settings
    from app.brand_discovery.rules import Policy
    from app.brand_discovery.service import admin_override

    try:
        version = get_brand_discovery_settings().policy.version
    except Exception:  # noqa: BLE001
        version = Policy().version
    try:
        admin_override(db, candidate_id, body.action, f"admin:{admin.id}", version)
    except LookupError:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Candidate not found") from None
    audit.record(db, admin, f"brand_candidate.{body.action}", "brand_candidate", candidate_id, {})
    db.commit()
    return views.candidate_detail(db, candidate_id)


# ------------------------------------------------------------------------------ Phase 15B: signals / events
EventStatus = Literal["candidate", "accepted", "rejected"]
ReviewSource = Literal["manual", "auto_policy", "discovery_candidate", "unreviewed"]


@router.get("/signals")
def signals_summary(admin: AdminUser, db: DbSession) -> dict:
    from app.signals import views
    from app.signals.config import EligibilityPolicy, get_signal_settings

    try:
        settings = get_signal_settings()
        policy, version = settings.policy.as_dict(), settings.classification_version
    except Exception:  # noqa: BLE001: settings unavailable in this process; show defaults
        policy, version = EligibilityPolicy().as_dict(), None
    return views.summary(db) | {"policy": policy, "classification_version": version}


@router.get("/signals/events")
def signals_events(admin: AdminUser, db: DbSession, page: PageParam = DEFAULT_PAGE,
                   page_size: Annotated[int, Query(ge=1, le=100)] = 25,
                   status_filter: Annotated[EventStatus | None, Query(alias="status")] = None,
                   signal_type: Annotated[str | None, Query(pattern=r"^[a-z][a-z0-9_]{1,49}$")] = None,
                   review_source: ReviewSource | None = None,
                   q: Annotated[str | None, Query(max_length=100)] = None) -> dict:
    from app.signals import views

    items, total = views.list_events(db, status=status_filter, signal_type=signal_type, review_source=review_source,
                                     q=q.strip() if q else None, limit=page_size, offset=(page - 1) * page_size)
    return {"items": items, "total": total, "page": page, "page_size": page_size}


@router.get("/signals/events/{event_id}")
def signals_event(event_id: uuid.UUID, admin: AdminUser, db: DbSession) -> dict:
    from app.signals import views

    detail = views.event_detail(db, event_id)
    if detail is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Event not found")
    return detail


class EventActionIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal["accept", "reject", "reconsider"]
    signal_type: str | None = Field(default=None, pattern=r"^[a-z][a-z0-9_]{1,49}$")
    notes: str | None = Field(default=None, max_length=1000)


@router.post("/signals/events/{event_id}/actions")
def signals_event_action(event_id: uuid.UUID, body: EventActionIn, admin: AdminWrite, db: DbSession) -> dict:
    """Optional correction (routine processing needs none). accept/reject are sticky manual decisions the automatic
    policy never changes; reconsider hands the event back to the policy. Audited."""
    from app.matching.review import ReviewError
    from app.signals import views
    from app.signals.service import override_event

    try:
        override_event(db, event_id, body.action, f"admin:{admin.id}", signal_type=body.signal_type, notes=body.notes)
    except ReviewError as exc:
        db.rollback()
        code = status.HTTP_404_NOT_FOUND if "not found" in str(exc) else status.HTTP_422_UNPROCESSABLE_ENTITY
        raise HTTPException(code, detail=str(exc)) from None
    audit.record(db, admin, f"event.{body.action}", "event", event_id,
                 {"signal_type": body.signal_type} if body.signal_type else {})
    db.commit()
    return views.event_detail(db, event_id)


# ------------------------------------------------------------------------------ Phase 15C: research / sources / identity
ResearchStatus = Literal["queued", "running", "succeeded", "no_finding", "failed", "cancelled", "skipped"]
ResearchKind = Literal["brand_discovery", "identity_resolution", "brand_enrichment", "event_investigation",
                       "opportunity_validation", "niche_discovery", "source_discovery"]


@router.get("/research")
def research_summary(admin: AdminUser, db: DbSession) -> dict:
    from app.research import views

    return views.summary(db)


@router.get("/research/tasks")
def research_tasks(admin: AdminUser, db: DbSession, page: PageParam = DEFAULT_PAGE,
                   page_size: Annotated[int, Query(ge=1, le=100)] = 25,
                   status_filter: Annotated[ResearchStatus | None, Query(alias="status")] = None,
                   kind: ResearchKind | None = None) -> dict:
    from app.research import views

    items, total = views.list_tasks(db, status=status_filter, kind=kind, limit=page_size,
                                    offset=(page - 1) * page_size)
    return {"items": items, "total": total, "page": page, "page_size": page_size}


@router.get("/research/tasks/{task_id}")
def research_task(task_id: uuid.UUID, admin: AdminUser, db: DbSession) -> dict:
    from app.research import views

    detail = views.task_detail(db, task_id)
    if detail is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Task not found")
    return detail


class ResearchTaskIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["brand_enrichment", "event_investigation", "opportunity_validation", "niche_discovery",
                  "brand_discovery", "identity_resolution"]
    brand_id: uuid.UUID | None = None
    other_brand_id: uuid.UUID | None = None  # identity_resolution only
    event_id: uuid.UUID | None = None
    category: str | None = Field(default=None, pattern=r"^[a-z_]{2,40}$")
    query: str | None = Field(default=None, min_length=3, max_length=160)


@router.post("/research/tasks", status_code=status.HTTP_201_CREATED)
def create_research_task(body: ResearchTaskIn, admin: AdminWrite, db: DbSession) -> dict:
    """Ask the research worker to investigate something now (high priority). IDs are validated against the
    database; free text is limited to a search query (public terms only; never paste creator data)."""
    from sqlalchemy import text as sql

    from app.research import views
    from app.research.planner import CATEGORY_LABELS, Proposal, enqueue

    params: dict = {}
    brand_id, event_id = body.brand_id, body.event_id
    key_suffix = ""
    if body.kind in ("event_investigation", "opportunity_validation"):
        if event_id is None:
            raise HTTPException(422, detail="event_id is required")
        row = db.execute(sql("SELECT e.brand_id, b.name, e.signal_type FROM events e JOIN brands b ON b.id = e.brand_id "
                             "WHERE e.id = :e"), {"e": event_id}).first()
        if row is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Event not found")
        brand_id, params = row.brand_id, {"brand_name": row.name, "signal_type": row.signal_type}
        key_suffix = str(event_id)
    elif body.kind == "brand_enrichment":
        name = db.execute(sql("SELECT name FROM brands WHERE id = :b AND is_active"), {"b": brand_id}).scalar() \
            if brand_id else None
        if name is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Active brand not found")
        params, key_suffix = {"brand_name": name}, str(brand_id)
    elif body.kind == "identity_resolution":
        if not (brand_id and body.other_brand_id) or brand_id == body.other_brand_id:
            raise HTTPException(422, detail="brand_id and a different other_brand_id are required")
        found = db.execute(sql("SELECT count(*) FROM brands WHERE id IN (:a, :b)"),
                           {"a": brand_id, "b": body.other_brand_id}).scalar()
        if found != 2:
            raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Brand not found")
        a, b = sorted((brand_id, body.other_brand_id), key=str)
        params, key_suffix, brand_id = {"brand_a": str(a), "brand_b": str(b)}, f"{a}:{b}", None
    elif body.kind == "niche_discovery":
        if body.category not in CATEGORY_LABELS:
            raise HTTPException(422, detail="unknown category")
        params, key_suffix = {"category": body.category, "label": CATEGORY_LABELS[body.category]}, body.category
    else:  # brand_discovery
        if not body.query:
            raise HTTPException(422, detail="query is required")
        q = " ".join(body.query.split())
        params, key_suffix = {"query": q}, q.lower()
    task_id = enqueue(db, Proposal(body.kind, f"admin:{body.kind}:{key_suffix}", 90, params, brand_id=brand_id,
                                   event_id=event_id), origin="admin", requested_by=f"admin:{admin.id}")
    if task_id is None:
        raise HTTPException(status.HTTP_409_CONFLICT, detail="An identical task is already queued or running")
    audit.record(db, admin, "research_task.create", "research_task", task_id, {"kind": body.kind})
    db.commit()
    return views.task_detail(db, task_id)


@router.post("/research/tasks/{task_id}/cancel")
def cancel_research_task(task_id: uuid.UUID, admin: AdminWrite, db: DbSession) -> dict:
    from app.research import views
    from app.research.service import cancel_task

    if not cancel_task(db, task_id, f"admin:{admin.id}"):
        db.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT, detail="Only queued tasks can be cancelled")
    audit.record(db, admin, "research_task.cancel", "research_task", task_id, {})
    db.commit()
    return views.task_detail(db, task_id)


@router.get("/source-health")
def source_health(admin: AdminUser, db: DbSession) -> dict:
    from app.research import views

    return {"items": views.source_health(db)}


@router.get("/pipeline-health")
def pipeline_health(admin: AdminUser, db: DbSession) -> dict:
    """Phase 15D: provider status, creator match queue and research scheduling fairness (aggregates only)."""
    from app.research import views

    return views.pipeline_health(db)


@router.get("/identity/duplicates")
def identity_duplicates(admin: AdminUser, db: DbSession) -> dict:
    from app.research import views

    return {"items": views.duplicates(db), "merges": views.merges(db)}


@router.get("/identity/merges")
def identity_merges(admin: AdminUser, db: DbSession) -> dict:
    from app.research import views

    return {"items": views.merges(db)}


class MergeIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    source_brand_id: uuid.UUID
    target_brand_id: uuid.UUID
    notes: str | None = Field(default=None, max_length=500)


@router.post("/identity/merge")
def identity_merge(body: MergeIn, admin: AdminWrite, db: DbSession) -> dict:
    """Consolidate a duplicate brand into another. Nothing is deleted: the source becomes inactive with
    merged_into_id, its names become aliases of the target, and the pipelines relink and re-evaluate. Audited."""
    from app.identity import MergeError, merge_brands
    from app.research import views

    try:
        merge_id = merge_brands(db, body.source_brand_id, body.target_brand_id, method="manual",
                                evidence={"notes": body.notes} if body.notes else {}, actor=f"admin:{admin.id}")
    except MergeError as exc:
        db.rollback()
        code = status.HTTP_404_NOT_FOUND if "unknown" in str(exc) else status.HTTP_422_UNPROCESSABLE_ENTITY
        raise HTTPException(code, detail=str(exc)) from None
    audit.record(db, admin, "brand.merge", "brand", body.source_brand_id,
                 {"target_brand_id": str(body.target_brand_id), "merge_id": str(merge_id)})
    db.commit()
    return {"merge_id": str(merge_id), "merges": views.merges(db, 10)}
