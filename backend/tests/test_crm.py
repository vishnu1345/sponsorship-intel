"""Creator CRM: relationship per brand, stage transitions, history, notes, tenant isolation, worker compatibility.
SYNTHETIC fixtures only (_test database)."""

from __future__ import annotations

import threading
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import func, select, text

from app import crm
from app.db import get_sessionmaker
from app.models import CreatorBrandNote, CreatorBrandRelationship, CrmStatusHistory, Lead
from tests.conftest import csrf_headers
from tests.matching_helpers import matcher
from tests.test_leads_api import world_with_api_creators


def _glow_leads(client, w):
    items = client.get("/creators/me/leads?status=all").json()["items"]
    glow = [i for i in items if i["brand"]["id"] == str(w["brands"]["glowleaf"])]
    assert len(glow) >= 2, "fixture must give two leads of one brand"
    return glow


def test_default_stage_is_new_without_relationship(make_client):
    w, a, *_ = world_with_api_creators(make_client)
    items = a.get("/creators/me/leads").json()["items"]
    assert all(i["crm"]["stage"] == "new" and i["crm"]["relationship_id"] is None for i in items)
    assert all(i["opportunity_kind"] in ("explicit_collaboration", "potential", "brand_intelligence") for i in items)
    with get_sessionmaker()() as s:
        assert s.scalar(select(func.count()).select_from(CreatorBrandRelationship)) == 0  # lazily created


def test_stage_change_shared_across_brand_leads_with_history(make_client):
    w, a, *_ = world_with_api_creators(make_client)
    l1, l2 = _glow_leads(a, w)[:2]
    r = a.patch(f"/creators/me/leads/{l1['id']}/status", headers=csrf_headers(a),
                json={"stage": "researching", "reason": "SYNTHETIC: reading their site"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["changed"] and body["crm"]["stage"] == "researching" and body["shared_with_leads"] >= 2
    assert a.get(f"/creators/me/leads/{l2['id']}").json()["crm"]["stage"] == "researching"
    # same stage again: no-op, no history row
    r2 = a.patch(f"/creators/me/leads/{l2['id']}/status", headers=csrf_headers(a), json={"stage": "researching"})
    assert r2.json()["changed"] is False
    a.patch(f"/creators/me/leads/{l2['id']}/status", headers=csrf_headers(a), json={"stage": "contacted"})
    hist = a.get(f"/creators/me/leads/{l1['id']}/status-history").json()
    assert [h["new_stage"] for h in hist["items"]] == ["contacted", "researching"]
    assert hist["items"][1]["previous_stage"] == "new" and hist["items"][1]["reason"] == "SYNTHETIC: reading their site"
    assert hist["items"][0]["lead_id"] == l2["id"] and hist["items"][0]["actor"] == "creator"
    assert hist["crm"]["first_contacted_at"] and hist["crm"]["contact_source"] == "creator_reported"
    # filter by CRM stage
    listed = a.get("/creators/me/leads?status=all&crm_stage=contacted").json()["items"]
    assert {i["id"] for i in listed} >= {l1["id"], l2["id"]}
    assert all(i["crm"]["stage"] == "new" for i in a.get("/creators/me/leads?status=all&crm_stage=new").json()["items"])
    assert a.get("/creators/me/leads?crm_stage=bogus").status_code == 422


def test_transition_rules(make_client):
    w, a, *_ = world_with_api_creators(make_client)
    lead = _glow_leads(a, w)[0]["id"]
    u = f"/creators/me/leads/{lead}/status"
    h = csrf_headers(a)
    assert a.patch(u, headers=h, json={"stage": "awaiting_reply"}).status_code == 409  # needs a recorded contact
    assert a.patch(u, headers=h, json={"stage": "won"}).status_code == 422
    assert a.patch(u, headers=h, json={"stage": "researching", "contacted_at": datetime.now(UTC).isoformat()}
                   ).status_code == 409
    past = (datetime.now(UTC) - timedelta(days=3)).isoformat()
    r = a.patch(u, headers=h, json={"stage": "contacted", "contacted_at": past})
    assert r.status_code == 200 and r.json()["crm"]["first_contacted_at"].startswith(past[:16])
    assert a.patch(u, headers=h, json={"stage": "contacted", "contacted_at": "2020-01-01T00:00:00+00:00"}
                   ).status_code == 409  # older than 365 days
    assert a.patch(u, headers=h, json={"stage": "contacted"}).json()["changed"] is False
    assert a.patch(u, headers=h, json={"stage": "awaiting_reply"}).status_code == 200
    assert a.patch(u, headers=h, json={"stage": "contacted"}).status_code == 200  # contacted again (follow-up)
    crm_now = a.get(f"/creators/me/leads/{lead}").json()["crm"]
    assert crm_now["last_contacted_at"] >= crm_now["first_contacted_at"]
    for stage in ("not_interested", "closed", "researching", "interested", "closed", "contacted"):  # reopen/correct
        assert a.patch(u, headers=h, json={"stage": stage}).status_code == 200, stage
    assert a.patch(u, headers=h, json={"stage": "awaiting_reply", "reason": "x" * 501}).status_code == 422
    assert a.patch(u, headers=h, json={"stage": "researching", "extra": 1}).status_code == 422
    assert a.patch(u, headers=h, json={"stage": "researching", "creator_id": str(uuid.uuid4())}).status_code == 422


def test_transition_table_is_documented_and_complete():
    from app.models import CRM_STAGES
    assert set(crm.ALLOWED_TRANSITIONS) == set(CRM_STAGES) == set(crm.STAGE_DESCRIPTIONS)
    for src, dsts in crm.ALLOWED_TRANSITIONS.items():
        assert src not in dsts and dsts <= set(CRM_STAGES)
    # interested is reachable only by explicit creator action: no code path besides change_stage writes stages
    assert "interested" in crm.ALLOWED_TRANSITIONS["new"]


def test_csrf_and_auth_required(make_client):
    w, a, b, *_ = world_with_api_creators(make_client)
    lead = _glow_leads(a, w)[0]["id"]
    assert a.patch(f"/creators/me/leads/{lead}/status", json={"stage": "researching"}).status_code == 403
    assert a.post(f"/creators/me/leads/{lead}/notes", json={"content": "x"}).status_code == 403
    anon = make_client()
    assert anon.get(f"/creators/me/leads/{lead}/status-history").status_code == 401
    assert anon.get(f"/creators/me/leads/{lead}/notes").status_code == 401


def test_cross_tenant_isolation(make_client):
    w, a, b, pa, pb = world_with_api_creators(make_client)
    lead = _glow_leads(a, w)[0]["id"]
    a.patch(f"/creators/me/leads/{lead}/status", headers=csrf_headers(a), json={"stage": "contacted"})
    note = a.post(f"/creators/me/leads/{lead}/notes", headers=csrf_headers(a),
                  json={"content": "SYNTHETIC private note"}).json()
    hb = csrf_headers(b)
    assert b.patch(f"/creators/me/leads/{lead}/status", headers=hb, json={"stage": "closed"}).status_code == 404
    assert b.get(f"/creators/me/leads/{lead}/status-history").status_code == 404
    assert b.get(f"/creators/me/leads/{lead}/notes").status_code == 404
    assert b.patch(f"/creators/me/leads/{lead}/notes/{note['id']}", headers=hb, json={"content": "hack"}
                   ).status_code == 404
    assert b.delete(f"/creators/me/leads/{lead}/notes/{note['id']}", headers=hb).status_code == 404
    # B's own leads (if any) show nothing of A's relationship; shared contact endpoint has no CRM data
    for i in b.get("/creators/me/leads?status=all").json()["items"]:
        assert i["crm"]["stage"] == "new"
    assert "SYNTHETIC private note" not in str(a.get(f"/brands/{w['brands']['glowleaf']}/contacts").json())
    assert a.get(f"/creators/me/leads/{lead}").json()["crm"]["stage"] == "contacted"


def test_notes_crud_validation_and_sharing(make_client):
    w, a, *_ = world_with_api_creators(make_client)
    l1, l2 = _glow_leads(a, w)[:2]
    h = csrf_headers(a)
    u = f"/creators/me/leads/{l1['id']}/notes"
    assert a.get(u).json()["items"] == []
    assert a.post(u, headers=h, json={"content": "   "}).status_code == 422
    assert a.post(u, headers=h, json={"content": "x" * 5001}).status_code == 422
    assert a.post(u, headers=h, json={"content": "bad\x00char"}).status_code == 422
    html = "<script>alert(1)</script> SYNTHETIC note"
    n = a.post(u, headers=h, json={"content": html})
    assert n.status_code == 201 and n.json()["content"] == html  # stored verbatim; rendered as text by the UI
    nid = n.json()["id"]
    assert [x["id"] for x in a.get(f"/creators/me/leads/{l2['id']}/notes").json()["items"]] == [nid]  # brand-wide
    e = a.patch(f"{u}/{nid}", headers=h, json={"content": "edited SYNTHETIC note"})
    assert e.status_code == 200 and e.json()["content"] == "edited SYNTHETIC note"
    assert a.patch(f"{u}/{uuid.uuid4()}", headers=h, json={"content": "x"}).status_code == 404
    # a note does not change the stage
    assert a.get(f"/creators/me/leads/{l1['id']}").json()["crm"]["stage"] == "new"
    assert a.delete(f"{u}/{nid}", headers=h).status_code == 204
    assert a.delete(f"{u}/{nid}", headers=h).status_code == 404
    assert a.get(u).json()["items"] == []


def test_crm_changes_preserve_scores_feedback_and_notification(make_client):
    w, a, *_ = world_with_api_creators(make_client)
    lead = _glow_leads(a, w)[0]
    a.post(f"/creators/me/leads/{lead['id']}/feedback", headers=csrf_headers(a), json={"action": "save"})
    with get_sessionmaker()() as s:
        s.execute(text("UPDATE leads SET last_notified_at = now() - interval '1 day' WHERE id = :i"),
                  {"i": lead["id"]})  # labelled test fixture
        s.commit()
        before = s.execute(text("SELECT score, status, relevance_feedback, last_notified_at, score_breakdown "
                                "FROM leads WHERE id = :i"), {"i": lead["id"]}).one()
    a.patch(f"/creators/me/leads/{lead['id']}/status", headers=csrf_headers(a), json={"stage": "interested"})
    a.post(f"/creators/me/leads/{lead['id']}/notes", headers=csrf_headers(a), json={"content": "SYNTHETIC"})
    with get_sessionmaker()() as s:
        after = s.execute(text("SELECT score, status, relevance_feedback, last_notified_at, score_breakdown "
                               "FROM leads WHERE id = :i"), {"i": lead["id"]}).one()
    assert tuple(before) == tuple(after)


def test_matching_rerun_and_expiry_keep_crm(make_client):
    w, a, *_ = world_with_api_creators(make_client)
    lead = _glow_leads(a, w)[0]
    a.patch(f"/creators/me/leads/{lead['id']}/status", headers=csrf_headers(a), json={"stage": "contacted"})
    a.post(f"/creators/me/leads/{lead['id']}/notes", headers=csrf_headers(a), json={"content": "SYNTHETIC note"})
    with get_sessionmaker()() as s:
        rel_before = s.execute(text("SELECT id, crm_stage, first_contacted_at, updated_at FROM "
                                    "creator_brand_relationships")).all()
        hist_before = s.scalar(select(func.count()).select_from(CrmStatusHistory))
        # expire every Glowleaf event, then rerun matching twice
        s.execute(text("UPDATE events SET expires_at = now() - interval '1 day' WHERE brand_id = :b"),
                  {"b": w["brands"]["glowleaf"]})
        s.commit()
    matcher().run(now=datetime.now(UTC))
    matcher().run(now=datetime.now(UTC) + timedelta(hours=1))
    with get_sessionmaker()() as s:
        assert s.execute(text("SELECT id, crm_stage, first_contacted_at, updated_at FROM "
                              "creator_brand_relationships")).all() == rel_before
        assert s.scalar(select(func.count()).select_from(CrmStatusHistory)) == hist_before
        assert s.scalar(select(func.count()).select_from(CreatorBrandNote)) == 1
        assert s.scalar(select(Lead.status).where(Lead.id == uuid.UUID(lead["id"]))) == "expired"
    assert a.get(f"/creators/me/leads/{lead['id']}").json()["crm"]["stage"] == "contacted"


def test_matching_code_never_writes_crm_tables():
    import inspect

    import app.matching.service as service
    import app.workers.matching_worker as worker
    for mod in (service, worker):
        src = inspect.getsource(mod)
        for name in ("creator_brand_relationships", "CreatorBrandRelationship", "crm_status_history",
                     "creator_brand_notes", "crm_stage"):
            assert name not in src


def test_notes_never_reach_search_agents_or_embeddings():
    import inspect

    import app.agents.tools as tools
    import app.embeddings.inputs as inputs
    import app.matching.inputs as minputs
    import app.search.service as search
    for mod in (tools, inputs, minputs, search):
        src = inspect.getsource(mod)
        assert "creator_brand_notes" not in src and "CreatorBrandNote" not in src


def test_concurrent_stage_updates_single_relationship(make_client):
    w, a, *_ = world_with_api_creators(make_client)
    lead = _glow_leads(a, w)[0]
    with get_sessionmaker()() as s:
        creator, brand = s.execute(select(Lead.creator_id, Lead.brand_id).where(Lead.id == uuid.UUID(lead["id"]))).one()
    errors: list[Exception] = []

    def worker(stage):
        try:
            with get_sessionmaker()() as s:
                crm.change_stage(s, creator, brand, stage)
                s.commit()
        except Exception as exc:  # pragma: no cover - reported below
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(st,)) for st in ("researching", "researching", "contacted",
                                                                        "researching")]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not errors
    with get_sessionmaker()() as s:
        assert s.scalar(select(func.count()).select_from(CreatorBrandRelationship)) == 1
        hist = s.execute(select(CrmStatusHistory.previous_stage, CrmStatusHistory.new_stage)
                         .order_by(CrmStatusHistory.created_at)).all()
        # every history row is a real change, and the chain is consistent
        assert all(p != n for p, n in hist)
        for (p1, n1), (p2, _n2) in zip(hist, hist[1:]):
            assert n1 == p2


def test_history_db_refuses_no_op_rows(make_client):
    w, a, *_ = world_with_api_creators(make_client)
    lead = _glow_leads(a, w)[0]
    a.patch(f"/creators/me/leads/{lead['id']}/status", headers=csrf_headers(a), json={"stage": "researching"})
    with get_sessionmaker()() as s:
        rel = s.scalar(select(CreatorBrandRelationship))
        s.add(CrmStatusHistory(relationship_id=rel.id, creator_id=rel.creator_id, previous_stage="new",
                               new_stage="new"))
        with pytest.raises(Exception):
            s.flush()


def test_lead_detail_has_brand_overview_and_evidence_fields(make_client):
    w, a, *_ = world_with_api_creators(make_client)
    lead = _glow_leads(a, w)[0]
    d = a.get(f"/creators/me/leads/{lead['id']}").json()
    assert d["brand"]["description"] and d["brand"]["industries"][0]["key"] == "beauty_personal_care"
    assert d["brand"]["niches"] and "business_models" in d["brand"]
    assert {"status", "first_seen_at", "first_published_at", "collaboration_confirmed", "event_date_source"} \
        <= set(d["event"])
    ev = d["evidence"][0]
    assert {"retrieved_at", "summary", "supports_claim", "published_at", "source", "url"} <= set(ev)
    assert d["crm"]["related_leads"] and all(r["id"] != lead["id"] for r in d["crm"]["related_leads"])
