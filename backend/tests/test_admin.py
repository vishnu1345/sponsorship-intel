"""Administrator authorization, provisioning, audit, brand/source management and jobs (Phase 14). SYNTHETIC data only."""

from __future__ import annotations

import threading
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import text

from app import admin_cli, jobs
from app.db import get_sessionmaker
from app.models import AdminJob
from tests.conftest import PASSWORD, csrf_headers, login, register_and_login
from tests.digest_helpers import q


def x(sql, **p):
    with get_sessionmaker()() as s:
        s.execute(text(sql), p)
        s.commit()


def make_admin(make_client, email="root@example.com"):
    c = make_client()
    register_and_login(c, email)
    assert admin_cli.main(["grant", "--email", email]) == 0
    return c


def user_client(make_client, email="plain@example.com"):
    c = make_client()
    register_and_login(c, email)
    return c


ADMIN_ROUTES = [("GET", "/admin/overview"), ("GET", "/admin/brands"), ("GET", f"/admin/brands/{uuid.uuid4()}"),
                ("POST", "/admin/brands"), ("PATCH", f"/admin/brands/{uuid.uuid4()}"), ("GET", "/admin/sources"),
                ("GET", f"/admin/sources/{uuid.uuid4()}"), ("POST", "/admin/sources"), ("PATCH", f"/admin/sources/{uuid.uuid4()}"),
                ("POST", "/admin/jobs"), ("GET", "/admin/jobs"), ("GET", f"/admin/jobs/{uuid.uuid4()}"), ("GET", "/admin/audit"),
                ("GET", "/admin/brand-discovery"), ("GET", "/admin/brand-discovery/candidates"),
                ("GET", f"/admin/brand-discovery/candidates/{uuid.uuid4()}"),
                ("POST", f"/admin/brand-discovery/candidates/{uuid.uuid4()}/actions"),
                ("GET", "/admin/signals"), ("GET", "/admin/signals/events"),
                ("GET", f"/admin/signals/events/{uuid.uuid4()}"),
                ("POST", f"/admin/signals/events/{uuid.uuid4()}/actions"),
                ("GET", "/admin/research"), ("GET", "/admin/research/tasks"),
                ("GET", f"/admin/research/tasks/{uuid.uuid4()}"), ("POST", "/admin/research/tasks"),
                ("POST", f"/admin/research/tasks/{uuid.uuid4()}/cancel"), ("GET", "/admin/source-health"), ("GET", "/admin/pipeline-health"),
                ("GET", "/admin/identity/duplicates"), ("GET", "/admin/identity/merges"),
                ("POST", "/admin/identity/merge")]


def call(c, method, path, body=None, csrf=True):
    return c.request(method, path, json=body if body is not None else {}, headers=csrf_headers(c) if csrf else {})


# ---------------------------------------------------------------------------------------- authorization
def test_every_admin_route_rejects_anonymous_and_non_admins(make_client, client):
    plain = user_client(make_client)
    for method, path in ADMIN_ROUTES:
        assert call(client, method, path, csrf=False).status_code == 401, (method, path)
        assert call(plain, method, path).status_code == 403, (method, path)
    assert q("SELECT count(*) FROM admin_jobs")[0][0] == 0 and q("SELECT count(*) FROM brands")[0][0] == 0


def test_admin_route_list_matches_the_tested_matrix():
    """Every /admin operation in the OpenAPI schema is in ADMIN_ROUTES, so the 401/403 matrix above cannot miss a new one."""
    from app.main import app
    ops = {(m.upper(), p) for p, item in app.openapi()["paths"].items() if p.startswith("/admin") for m in item}
    def is_id(part: str) -> bool:
        try:
            uuid.UUID(part)
            return True
        except ValueError:
            return "{" in part

    norm = lambda path: "/".join("{id}" if is_id(part) else part for part in path.split("/"))  # noqa: E731
    tested = {(m, norm(p)) for m, p in ADMIN_ROUTES}
    assert {(m, norm(p)) for m, p in ops} == tested and len(ops) == 31


def test_legacy_api_key_does_not_grant_session_admin(make_client):
    from tests.conftest import admin_headers
    c = make_client()
    assert c.get("/admin/overview", headers=admin_headers()).status_code == 401
    plain = user_client(make_client)
    assert plain.get("/admin/overview", headers=admin_headers()).status_code == 403


def test_admin_can_read_and_revocation_is_immediate(make_client):
    a = make_admin(make_client)
    assert a.get("/admin/overview").status_code == 200
    assert a.get("/users/me").json()["is_admin"] is True
    assert admin_cli.main(["revoke", "--email", "root@example.com"]) == 0
    assert a.get("/admin/overview").status_code == 403  # same session cookie, no re-login
    assert a.get("/users/me").json()["is_admin"] is False


def test_admin_writes_need_csrf_and_trusted_origin(make_client):
    a = make_admin(make_client)
    body = {"name": "Synthetic Brand CSRF"}
    assert a.post("/admin/brands", json=body).status_code == 403
    assert a.post("/admin/jobs", json={"kind": "crawl"}).status_code == 403
    assert a.post("/admin/brands", json=body, headers=csrf_headers(a) | {"Origin": "https://evil.example"}).status_code == 403
    assert q("SELECT count(*) FROM brands")[0][0] == 0 and q("SELECT count(*) FROM admin_jobs")[0][0] == 0


# -------------------------------------------------------------------------------------------- provisioning
def test_no_api_can_grant_admin(make_client):
    c = make_client()
    assert c.post("/auth/signup", json={"email": "nope@example.com", "password": PASSWORD, "is_admin": True}).status_code == 422
    assert q("SELECT count(*) FROM users WHERE email = 'nope@example.com'")[0][0] == 0
    register_and_login(c, "sneaky@example.com")
    for method, path, body in (("POST", "/users/profile", {"display_name": "x", "categories": ["beauty"], "audience_size": 5,
                                                           "ig_handle": "x_y", "accept_terms": True, "is_admin": True}),
                               ("PUT", "/creators/me/matching-profile", {"is_admin": True})):
        c.request(method, path, json=body, headers=csrf_headers(c))
    assert q("SELECT is_admin FROM users WHERE email = 'sneaky@example.com'")[0][0] is not True
    assert c.get("/admin/overview").status_code in (401, 403)


def test_cli_grant_revoke_list_audit(make_client, capsys):
    user_client(make_client, "ops@example.com")
    assert admin_cli.main(["grant", "--email", "OPS@example.com"]) == 0
    assert admin_cli.main(["grant", "--email", "ops@example.com"]) == 0  # idempotent: "No change"
    assert admin_cli.main(["list"]) == 0 and "ops@example.com" in capsys.readouterr().out
    assert admin_cli.main(["grant", "--email", "ghost@example.com"]) == 1  # must exist already
    x("UPDATE users SET is_active = false WHERE email = 'ops@example.com'")
    assert admin_cli.main(["revoke", "--email", "ops@example.com"]) == 0
    assert admin_cli.main(["grant", "--email", "ops@example.com"]) == 1  # deactivated accounts are refused
    assert [r[0] for r in q("SELECT action FROM admin_audit_log ORDER BY created_at")] == ["admin.grant", "admin.revoke"]
    assert q("SELECT actor_label FROM admin_audit_log LIMIT 1")[0][0] == "cli"


# ------------------------------------------------------------------------------------- brands and sources
def test_brand_management_search_pagination_audit(make_client):
    a = make_admin(make_client)
    for n in ("Synthetic Alpha Co", "Synthetic Beta Co", "Other Gamma Ltd"):
        r = a.post("/admin/brands", json={"name": n, "website": "https://example.com/" + n.split()[1].lower()}, headers=csrf_headers(a))
        assert r.status_code == 201, r.text
    dup = a.post("/admin/brands", json={"name": "  synthetic  ALPHA co ", "website": "http://example.com/alpha"}, headers=csrf_headers(a))
    assert dup.status_code == 409  # existing validation/conflict rules
    assert a.post("/admin/brands", json={"name": "X", "evil": 1}, headers=csrf_headers(a)).status_code == 422
    page = a.get("/admin/brands?q=synthetic&page_size=1").json()
    assert page["total"] == 2 and len(page["items"]) == 1 and page["items"][0]["discovery_method"] == "manual"
    bid = page["items"][0]["id"]
    r = a.patch(f"/admin/brands/{bid}", json={"is_active": False}, headers=csrf_headers(a))
    assert r.status_code == 200 and r.json()["is_active"] is False
    assert a.get("/admin/brands?q=synthetic&include_inactive=false").json()["total"] == 1
    assert a.get(f"/admin/brands/{bid}").status_code == 200  # admins can see inactive brands
    assert a.get("/admin/brands/00000000-0000-0000-0000-000000000000").status_code == 404
    rows = q("SELECT action, target_type, details, actor_label FROM admin_audit_log ORDER BY created_at")
    assert [r[0] for r in rows] == ["admin.grant"] + ["brand.create"] * 3 + ["brand.update"] and rows[-1][2] == {"fields": ["is_active"]}
    assert rows[1][3] == "root@example.com" and rows[0][3] == "cli"
    audit = a.get("/admin/audit").json()
    assert audit["total"] == 5 and audit["items"][0]["action"] == "brand.update"  # newest first; incl. the CLI grant


def test_source_management_filters_and_crawl_status(make_client):
    a = make_admin(make_client)
    mk = lambda n, u, **k: a.post("/admin/sources", json={"name": n, "homepage_url": "https://example.com", "source_type": "rss",  # noqa: E731
                                                          "source_url": u, **k}, headers=csrf_headers(a))
    s1 = mk("Synthetic Feed One", "https://example.com/one.xml").json()
    s2 = mk("Synthetic Feed Two", "https://example.com/two.xml", is_active=False).json()
    assert mk("Dup", "HTTP://example.com/one.xml/").status_code == 409
    assert a.post("/admin/sources", json={"name": "bad", "homepage_url": "ftp://x", "source_type": "rss", "source_url": "https://e.com/x"},
                  headers=csrf_headers(a)).status_code == 422
    x("INSERT INTO source_crawl_state (source_id, consecutive_failures, last_attempted_at) VALUES (:s, 3, now())", s=uuid.UUID(s2["id"]))
    x("INSERT INTO crawl_runs (id, source_id, started_at, finished_at, status, error_message) VALUES (gen_random_uuid(), :s, now(), now(), 'failed', "
      "'timeout fetching https://example.com/two.xml password=hunter2')", s=uuid.UUID(s2["id"]))
    assert a.get("/admin/sources?q=feed one").json()["total"] == 1
    assert a.get("/admin/sources?is_active=false").json()["total"] == 1
    failing = a.get("/admin/sources?failing=true").json()["items"]
    assert len(failing) == 1 and failing[0]["crawl"]["consecutive_failures"] == 3 and failing[0]["crawl"]["last_run_status"] == "failed"
    err = failing[0]["crawl"]["last_run_error"]
    assert "hunter2" not in err and "https://" not in err  # sanitized
    r = a.patch(f"/admin/sources/{s1['id']}", json={"is_active": False, "priority": 80}, headers=csrf_headers(a))
    assert r.status_code == 200 and r.json()["is_active"] is False and r.json()["crawl"]["last_run_status"] is None
    assert a.get("/admin/sources?page_size=1&page=2").json()["items"][0]["name"] in ("Synthetic Feed One", "Synthetic Feed Two")
    assert [r[0] for r in q("SELECT action FROM admin_audit_log WHERE action LIKE 'source.%' ORDER BY created_at")] == ["source.create", "source.create", "source.update"]


# -------------------------------------------------------------------------------------------------- jobs
def test_job_enqueue_returns_id_blocks_duplicates_and_limits_per_kind(make_client):
    a = make_admin(make_client)
    r = a.post("/admin/jobs", json={"kind": "crawl"}, headers=csrf_headers(a))
    assert r.status_code == 202 and r.json()["status"] == "queued" and r.headers["location"].endswith(r.json()["id"])
    first = r.json()["id"]
    dup = a.post("/admin/jobs", json={"kind": "crawl"}, headers=csrf_headers(a))
    assert dup.status_code == 409 and dup.json()["detail"]["job_id"] == first
    assert a.post("/admin/jobs", json={"kind": "rescore"}, headers=csrf_headers(a)).status_code == 202  # separate kind
    assert a.post("/admin/jobs", json={"kind": "rescore", "force": True}, headers=csrf_headers(a)).status_code == 422
    for bad in ({"kind": "shell"}, {"kind": "crawl", "cmd": "ls"}, {}):
        assert a.post("/admin/jobs", json=bad, headers=csrf_headers(a)).status_code == 422
    assert q("SELECT count(*) FROM admin_jobs")[0][0] == 2
    assert a.get(f"/admin/jobs/{first}").json()["status"] == "queued"
    assert a.get("/admin/jobs?kind=crawl").json()["total"] == 1 and a.get("/admin/jobs").json()["total"] == 2
    assert a.get("/admin/overview").json()["active_jobs"].__len__() == 2


def test_concurrent_enqueue_creates_one_job(make_client):
    admins = [make_admin(make_client, "a1@example.com"), make_admin(make_client, "a2@example.com")]
    res, barrier = [], threading.Barrier(2)

    def go(c):
        barrier.wait(); res.append(c.post("/admin/jobs", json={"kind": "crawl"}, headers=csrf_headers(c)).status_code)

    ts = [threading.Thread(target=go, args=(c,)) for c in admins]
    [t.start() for t in ts]; [t.join() for t in ts]
    assert sorted(res) == [202, 409] and q("SELECT count(*) FROM admin_jobs")[0][0] == 1


def test_claim_finish_lifecycle_results_and_sanitized_errors(make_client):
    a = make_admin(make_client)
    jid = a.post("/admin/jobs", json={"kind": "crawl", "force": True}, headers=csrf_headers(a)).json()["id"]
    sf = get_sessionmaker()
    with sf() as s1, sf() as s2:
        got = [jobs.claim_next(s1, "crawl"), jobs.claim_next(s2, "crawl")]
    assert got[0] is not None and got[1] is None and got[0].params == {"force": True}  # exactly one claimant
    assert jobs.claim_next(sf(), "rescore") is None
    running = a.get(f"/admin/jobs/{jid}").json()
    assert running["status"] == "running" and running["started_at"] and running["finished_at"] is None
    with sf() as s:
        assert jobs.finish(s, uuid.UUID(jid), uuid.uuid4(), result={"x": 1}) is False  # wrong token cannot finish
        assert jobs.finish(s, uuid.UUID(jid), got[0].claim_token, error_code="run_failed",
                           error_message="boom at https://secret.example/x?token=abc postgresql://u:pw@db/x " + "z" * 500) is True
        assert jobs.finish(s, uuid.UUID(jid), got[0].claim_token, result={"x": 1}) is False  # already finished
    done = a.get(f"/admin/jobs/{jid}").json()
    assert done["status"] == "failed" and done["error_code"] == "run_failed" and done["finished_at"] and done["duration_seconds"] is not None
    assert "secret.example" not in done["error_message"] and "pw@" not in done["error_message"] and len(done["error_message"]) <= 300
    assert a.post("/admin/jobs", json={"kind": "crawl"}, headers=csrf_headers(a)).status_code == 202  # slot is free again


def test_stale_running_job_is_failed_and_slot_freed(make_client):
    a = make_admin(make_client)
    jid = a.post("/admin/jobs", json={"kind": "rescore"}, headers=csrf_headers(a)).json()["id"]
    with get_sessionmaker()() as s:
        jobs.claim_next(s, "rescore")
    x("UPDATE admin_jobs SET started_at = now() - interval '2 hours'")
    j = a.get(f"/admin/jobs/{jid}").json()
    assert j["status"] == "failed" and j["error_code"] == "worker_interrupted"
    assert a.post("/admin/jobs", json={"kind": "rescore"}, headers=csrf_headers(a)).status_code == 202


def test_run_pending_executes_queued_jobs_and_isolates_failures(make_client):
    a = make_admin(make_client)
    sf = get_sessionmaker()
    ids = [a.post("/admin/jobs", json={"kind": "crawl"}, headers=csrf_headers(a)).json()["id"]]
    assert jobs.run_pending(sf, "crawl", lambda p: ({"sources_crawled": 2}, None, None)) == 1
    assert a.get(f"/admin/jobs/{ids[0]}").json()["result"] == {"sources_crawled": 2}
    ids.append(a.post("/admin/jobs", json={"kind": "crawl"}, headers=csrf_headers(a)).json()["id"])

    def boom(params):
        raise RuntimeError("secret internal detail https://x")

    assert jobs.run_pending(sf, "crawl", boom) == 1  # the loop survives
    j = a.get(f"/admin/jobs/{ids[1]}").json()
    assert j["status"] == "failed" and j["error_code"] == "internal_error" and "secret" not in (j["error_message"] or "")
    ids.append(a.post("/admin/jobs", json={"kind": "crawl"}, headers=csrf_headers(a)).json()["id"])
    assert jobs.run_pending(sf, "crawl", lambda p: (None, "busy", None)) == 1
    assert a.get(f"/admin/jobs/{ids[2]}").json()["error_message"] == jobs.ERROR_CODES["busy"]


def test_worker_wait_loop_runs_jobs_between_sleeps_and_stops_promptly(make_client, monkeypatch):
    a = make_admin(make_client)
    monkeypatch.setenv("JOB_POLL_SECONDS", "1")
    jid = a.post("/admin/jobs", json={"kind": "crawl"}, headers=csrf_headers(a)).json()["id"]
    stop = threading.Event()
    t = threading.Thread(target=jobs.wait_and_run, args=(stop, 30, get_sessionmaker(), "crawl", lambda p: ({"ok": True}, None, None)))
    t.start()
    for _ in range(40):
        if a.get(f"/admin/jobs/{jid}").json()["status"] == "succeeded":
            break
        threading.Event().wait(0.25)
    assert a.get(f"/admin/jobs/{jid}").json()["status"] == "succeeded"
    stop.set(); t.join(5)
    assert not t.is_alive()  # graceful shutdown during the long interval


def test_crawl_and_rescore_job_runners_map_results(make_client):
    from app.crawler.service import CycleResult, SourceResult
    from app.workers import rss_worker

    class FakeCrawler:
        def __init__(self, cycle): self.cycle, self.force = cycle, None
        def run_cycle(self, *, force=False):
            self.force = force
            return self.cycle

    now = datetime.now(UTC)
    ok = CycleResult(started_at=now, results=[SourceResult(uuid.uuid4(), "a", "success", articles_inserted=3),
                                              SourceResult(uuid.uuid4(), "b", "failed")], not_due=4)
    fc = FakeCrawler(ok)
    res, code, _ = rss_worker._crawl_job(fc, {"force": True})
    assert code is None and fc.force is True and res["articles_inserted"] == 3 and res["by_status"] == {"success": 1, "failed": 1} and res["not_due"] == 4
    all_failed = CycleResult(started_at=now, results=[SourceResult(uuid.uuid4(), "a", "failed")])
    assert rss_worker._crawl_job(FakeCrawler(all_failed), {})[1] == "run_failed"
    assert rss_worker._crawl_job(FakeCrawler(None), {}) == (None, "busy", None)  # advisory lock held elsewhere


def test_rescore_job_runs_matching_and_reports_counts(make_client):
    from tests.matching_helpers import matcher
    from app.workers import matching_worker
    from app.db import get_engine
    m = matcher()
    res, code, _ = matching_worker._rescore_job(get_engine(), m)
    assert code is None and res["status"] == "completed" and "creators_processed" in res
    assert q("SELECT trigger FROM matching_runs ORDER BY started_at DESC LIMIT 1")[0][0] == "manual"
