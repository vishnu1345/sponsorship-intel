"""Matching pipeline against the _test database (SYNTHETIC fixtures, hashing embedder, real pgvector):
eligibility, candidate promotion, embeddings, retrieval, upserts, lead states, cooldown, runs, worker."""

from __future__ import annotations

import threading
import uuid
from datetime import timedelta

import pytest
from sqlalchemy import create_engine, text

from app.agents.review import decide
from app.db import get_sessionmaker, normalize_database_url
from app.embeddings.client import DocumentEmbeddings
from app.matching import review as event_review
from app.matching.embeddings import pending
from app.matching.notifications import is_notification_eligible
from app.matching.service import MATCHING_LOCK_KEY
from app.matching.settings import MatchingSettings
from app.models import Event, Lead, LeadFeedback, MatchingRun
from app.workers import matching_worker
from tests.matching_helpers import NOW, add_candidate, add_creator, add_event, article, beauty_world, days_ago, \
    embedder, leads_of, matcher, source
from tests.search_helpers import add_registry_brand


def S():
    return get_sessionmaker()()


def lead_by_event(creator, event_id) -> Lead | None:
    with S() as s:
        return s.query(Lead).filter_by(creator_id=creator, event_id=event_id).one_or_none()


# ------------------------------------------------------------------------------------- eligibility
def test_relevant_strong_signal_ranks_first_irrelevant_strong_signal_excluded():
    w = beauty_world()
    report = matcher().run(now=NOW)
    assert report.status == "completed" and report.failures == 0
    rows = leads_of(w["creator"])
    assert rows[0]["event_id"] == w["events"]["glow_recruit"] and rows[0]["tier"] == "high"
    ids = {r["event_id"] for r in rows}
    assert w["events"]["ledgerly_recruit"] not in ids  # intent 100, but a finance brand for a beauty creator
    assert w["events"]["threadly_funding"] not in ids
    assert all(r["score_breakdown"]["final"]["eligible"] for r in rows)
    assert all(r["last_notified_at"] is None for r in rows)  # never set by matching


def test_unreviewed_and_rejected_events_never_become_leads():
    w = beauty_world()
    glow = w["brands"]["glowleaf"]
    cand = add_event(glow, "Glowleaf candidate event", signal="public_creator_recruitment", status="candidate",
                     articles=[article("Glowleaf candidate event", None, days_ago(1))])
    rej = add_event(glow, "Glowleaf rejected event", signal="public_creator_recruitment", status="rejected",
                    articles=[article("Glowleaf rejected event", None, days_ago(1))])
    matcher().run(now=NOW)
    ids = {r["event_id"] for r in leads_of(w["creator"])}
    assert cand not in ids and rej not in ids


def test_discovery_candidates_only_after_acceptance():
    w = beauty_world()
    glow = w["brands"]["glowleaf"]
    ev = [{"url": "https://glowleaforganics.example.com/creators", "title": "Glowleaf Organics creator programme",
           "published": days_ago(1), "excerpt": "We are inviting skincare creators"}]
    pending_c = add_candidate(glow, "Glowleaf creator programme", "Glowleaf invites skincare creators.",
                              signal="public_creator_recruitment", evidence=ev)
    rejected_c = add_candidate(glow, "Glowleaf rejected finding", "Synthetic observed fact.", signal="public_creator_recruitment",
                               status="rejected", evidence=[dict(ev[0], url="https://fixtures.example.com/r")])
    dup_c = add_candidate(glow, "Glowleaf duplicate finding", "Synthetic observed fact.", signal="public_creator_recruitment",
                          status="duplicate", evidence=[dict(ev[0], url="https://fixtures.example.com/d")])
    matcher().run(now=NOW)
    with S() as s:
        assert s.query(Event).filter(Event.origin == "discovery_candidate").count() == 0
    # acceptance promotes the candidate to an accepted event carrying its evidence
    with S() as s:
        decide(s, pending_c, "accept", "synthetic review", confirmed=True, now=NOW)
    with S() as s:
        promoted = s.query(Event).filter(Event.origin == "discovery_candidate").one()
        assert promoted.status == "accepted" and promoted.signal_type == "public_creator_recruitment"
        assert promoted.creator_collaboration_confirmed and promoted.representative_article_id is None
    matcher().run(now=NOW)
    lead = lead_by_event(w["creator"], promoted.id)
    assert lead is not None
    b = lead.score_breakdown
    assert b["intent"]["evidence"]["webpages"] == 1 and b["intent"]["evidence"]["primary_sources"] == 1  # brand domain
    assert rejected_c and dup_c  # never promoted
    with S() as s:
        assert s.query(Event).filter(Event.origin == "discovery_candidate").count() == 1


def test_candidate_without_registered_brand_not_promoted():
    beauty_world()
    c = add_candidate(None, "Unknown Co launch", "Synthetic observed fact.", signal="product_launch",
                      evidence=[{"url": "https://fixtures.example.com/u", "published": days_ago(1)}])
    with S() as s:
        decide(s, c, "accept", None, confirmed=False, now=NOW)
    with S() as s:
        assert s.query(Event).filter(Event.origin == "discovery_candidate").count() == 0


def test_snippet_only_candidate_event_is_weak():
    w = beauty_world()
    c = add_candidate(w["brands"]["glowleaf"], "Glowleaf campaign rumour", "Search snippet only.",
                      signal="marketing_campaign", evidence=[{"type": "search_result", "url": "https://x.example.com/s",
                                                              "title": "Glowleaf Organics campaign", "published": days_ago(1)}])
    with S() as s:
        decide(s, c, "accept", None, confirmed=False, now=NOW)
    r = matcher().run(now=NOW, persist=False)
    with S() as s:
        eid = s.query(Event.id).filter(Event.origin == "discovery_candidate").scalar()
    ev = next(e for e in matcher().event_context(NOW).intents.items() if e[0] == eid)[1]
    assert ev.score == 50 and any(a["code"] == "snippet_only" for a in ev.adjustments)
    assert r.status == "completed"


def test_event_review_functions():
    w = beauty_world()
    eid = add_event(w["brands"]["glowleaf"], "Glowleaf pending", signal=None, status="candidate",
                    articles=[article("Glowleaf pending", None, days_ago(1))])
    with S() as s:
        with pytest.raises(event_review.ReviewError):
            event_review.accept_event(s, eid, signal_type="sponsorship_guaranteed")
        with pytest.raises(event_review.ReviewError):
            event_review.accept_event(s, eid, signal_type="product_launch", collaboration_confirmed=True)
    with S() as s:
        e = event_review.accept_event(s, eid, signal_type="influencer_campaign", collaboration_confirmed=True,
                                      expires_at=NOW + timedelta(days=3), min_audience_size=1000, now=NOW)
        assert e.status == "accepted" and e.min_audience_size == 1000
    with S() as s:
        e = event_review.reject_event(s, eid, "not relevant", now=NOW)
        assert e.status == "rejected" and not e.creator_collaboration_confirmed


# ------------------------------------------------------------------------------------- embeddings
def test_creator_and_event_embeddings_versioned_and_regenerated_when_stale():
    w = beauty_world()
    matcher().run(now=NOW)
    with S() as s:
        row = s.execute(text("SELECT embedding_version_id, model_name, pipeline_version, input_hash FROM "
                             "creator_embeddings WHERE creator_profile_id = :c"), {"c": w["creator"]}).one()
        assert row[0] == 50 and row[1] == "test/hashing-bow" and row[2] == "c1"
        cols = [r[0] for r in s.execute(text("SELECT column_name FROM information_schema.columns "
                                             "WHERE table_name = 'creator_embeddings'"))]
        assert "input_text" not in cols  # private description text is not copied
        assert s.execute(text("SELECT count(*) FROM event_embeddings")).scalar() == 6
    second = matcher().run(now=NOW)
    assert second.embeddings_generated == 0
    with S() as s, s.begin():
        s.execute(text("UPDATE creator_profiles SET keywords = '{sunscreen,toner}' WHERE id = :c"), {"c": w["creator"]})
    third = matcher().run(now=NOW)
    assert third.embeddings_generated == 1
    with S() as s:
        assert s.execute(text("SELECT input_hash FROM creator_embeddings WHERE creator_profile_id = :c"),
                         {"c": w["creator"]}).scalar() != row[3]


class WrongModel:
    max_batch = 8

    def embed_documents(self, texts):
        return DocumentEmbeddings([[1.0] + [0.0] * 383 for _ in texts], [False] * len(texts), "other/model", "r")


def test_incompatible_embedder_stores_nothing_and_semantic_is_missing():
    w = beauty_world()
    r = matcher(embedder=WrongModel()).run(now=NOW)
    assert r.status == "partial" and any("embeddings" in e for e in r.errors)
    with S() as s:
        assert s.execute(text("SELECT count(*) FROM creator_embeddings")).scalar() == 0
        assert s.execute(text("SELECT count(*) FROM event_embeddings")).scalar() == 0
    lead = leads_of(w["creator"])[0]
    assert "semantic" in lead["score_breakdown"]["compatibility"]["missing"]


def test_no_embedder_degrades_to_taxonomy_and_niches():
    w = beauty_world()
    r = matcher(embedder=None).run(now=NOW)
    assert r.status == "completed"
    rows = leads_of(w["creator"])
    assert rows and rows[0]["event_id"] == w["events"]["glow_recruit"]


def test_creator_embeddings_never_exposed_by_search_or_agent():
    import inspect as pyinspect

    import app.agents.tools as tools
    import app.search.service as search
    for module in (tools, search):
        assert "creator_embeddings" not in pyinspect.getsource(module)


# ------------------------------------------------------------------------------- retrieval/ranking
def test_retrieval_bounded_and_exhaustive_mode():
    w = beauty_world()
    glow = w["brands"]["glowleaf"]
    for i in range(12):
        add_event(glow, f"Glowleaf skincare launch number {i}", signal="product_launch",
                  articles=[article(f"Glowleaf skincare launch number {i}", None, days_ago(1 + i / 10))])
    m = matcher()
    m.cfg = m.cfg.__class__(retrieval=m.cfg.retrieval.__class__(candidate_limit=5, semantic_event_pool=3,
                                                                 semantic_brand_pool=1))
    bounded = m.run(now=NOW, persist=False)
    assert bounded.candidates_retrieved == 5
    full = m.run(now=NOW, persist=False, exhaustive=True)
    assert full.candidates_retrieved == 18
    top_b = [e.event_id for e in bounded.evaluations[w["creator"]]]
    assert top_b[0] == full.evaluations[w["creator"]][0].event_id  # the best event is retrieved


def test_cross_category_candidates_allowed_by_semantics_and_niches():
    seed = beauty_world()
    # a lifestyle creator whose niche is Skincare gets beauty events via the niche path even with a weak category
    c = add_creator("lifestyle@example.com", ["lifestyle"], niches=["skincare"])
    matcher().run(now=NOW)
    assert any(r["event_id"] == seed["events"]["glow_recruit"] for r in leads_of(c))


def test_ordering_is_deterministic():
    w = beauty_world()
    a = [e.event_id for e in matcher().run(now=NOW, persist=False).evaluations[w["creator"]]]
    b = [e.event_id for e in matcher().run(now=NOW, persist=False).evaluations[w["creator"]]]
    assert a == b


def test_event_intent_persisted_once_per_scoring_version():
    beauty_world()
    matcher().run(now=NOW)
    matcher().run(now=NOW + timedelta(hours=1))
    with S() as s:
        rows = s.execute(text("SELECT scoring_version, count(*) FROM event_intent_scores GROUP BY 1")).all()
    assert rows == [("m15.2", 6)]


# ----------------------------------------------------------------------------------- upserts/states
def test_idempotent_reruns_create_no_duplicates():
    w = beauty_world()
    matcher().run(now=NOW)
    first = {r["id"]: r["first_matched_at"] for r in leads_of(w["creator"])}
    r2 = matcher().run(now=NOW + timedelta(hours=2))
    assert r2.leads_created == 0 and r2.leads_updated == len(first)
    after = leads_of(w["creator"])
    assert {r["id"]: r["first_matched_at"] for r in after} == first
    assert all(r["last_scored_at"] == NOW + timedelta(hours=2) for r in after)


def test_saved_dismissed_feedback_and_notification_preserved():
    w = beauty_world()
    matcher().run(now=NOW)
    rows = leads_of(w["creator"])
    saved, dismissed, notified = rows[0]["id"], rows[1]["id"], rows[2]["id"]
    with S() as s, s.begin():
        s.execute(text("UPDATE leads SET status = 'saved', relevance_feedback = 'relevant', feedback_at = :t "
                       "WHERE id = :i"), {"i": saved, "t": NOW})
        s.execute(text("UPDATE leads SET status = 'dismissed' WHERE id = :i"), {"i": dismissed})
        # LABELLED TEST FIXTURE: simulates a delivery that a future phase would record
        s.execute(text("UPDATE leads SET last_notified_at = :t WHERE id = :i"), {"i": notified, "t": NOW})
        s.add(LeadFeedback(lead_id=saved, creator_id=w["creator"], action="save", created_at=NOW))
    matcher().run(now=NOW + timedelta(days=1))
    with S() as s:
        by = {lead.id: lead for lead in s.query(Lead).filter_by(creator_id=w["creator"])}
        assert by[saved].status == "saved" and by[saved].relevance_feedback == "relevant"
        assert by[dismissed].status == "dismissed"
        assert by[notified].last_notified_at == NOW and by[notified].status == "active"
        assert s.query(LeadFeedback).count() == 1


def test_cooldown_excludes_only_from_notification():
    w = beauty_world()
    matcher().run(now=NOW)
    top = leads_of(w["creator"])[0]
    with S() as s, s.begin():  # LABELLED TEST FIXTURE: one simulated notification
        s.execute(text("UPDATE leads SET last_notified_at = :t WHERE id = :i"), {"i": top["id"], "t": NOW})
    matcher().run(now=NOW + timedelta(days=1))
    with S() as s:
        lead = s.get(Lead, top["id"])
        assert float(lead.score) > 0 and lead.status == "active"
        assert not is_notification_eligible(lead, NOW + timedelta(days=1))
        assert not is_notification_eligible(lead, NOW + timedelta(days=13, hours=23))
        assert is_notification_eligible(lead, NOW + timedelta(days=14))


def test_expired_deadline_marks_lead_expired_and_reactivates_when_eligible():
    w = beauty_world()
    matcher().run(now=NOW)
    eid = w["events"]["glow_recruit"]
    later = NOW + timedelta(days=11)  # past expires_at (NOW + 10 d)
    r = matcher().run(now=later)
    assert r.leads_expired >= 1
    lead = lead_by_event(w["creator"], eid)
    assert lead.status == "expired" and "expired_deadline" in lead.score_breakdown["final"]["reasons"]
    with S() as s, s.begin():
        s.execute(text("UPDATE events SET expires_at = :t WHERE id = :e"), {"t": later + timedelta(days=5), "e": eid})
    matcher().run(now=later)
    assert lead_by_event(w["creator"], eid).status == "active"


def test_rejected_event_withdraws_lead_but_dismissed_stays_dismissed():
    w = beauty_world()
    matcher().run(now=NOW)
    e1, e2 = w["events"]["glow_recruit"], w["events"]["glow_launch"]
    with S() as s, s.begin():
        s.execute(text("UPDATE leads SET status = 'dismissed' WHERE event_id = :e"), {"e": e2})
        s.execute(text("UPDATE events SET status = 'rejected', creator_collaboration_confirmed = false "
                       "WHERE id IN (:a, :b)"), {"a": e1, "b": e2})
    r = matcher().run(now=NOW + timedelta(hours=1))
    assert lead_by_event(w["creator"], e1).status == "withdrawn" and r.leads_withdrawn == 1
    assert lead_by_event(w["creator"], e2).status == "dismissed"


def test_profile_change_updates_scores_and_version_recorded():
    w = beauty_world()
    matcher().run(now=NOW)
    before = {r["event_id"]: float(r["score"]) for r in leads_of(w["creator"])}
    with S() as s, s.begin():
        s.execute(text("DELETE FROM creator_niches WHERE creator_profile_id = :c"), {"c": w["creator"]})
        s.execute(text("UPDATE creator_profiles SET keywords = '{}' WHERE id = :c"), {"c": w["creator"]})
    matcher().run(now=NOW)
    after = leads_of(w["creator"])
    assert any(float(r["score"]) != before[r["event_id"]] for r in after)
    assert all(r["scoring_version"] == "m15.2" for r in after)


def test_inactive_or_not_onboarded_creators_skipped():
    beauty_world()
    off = add_creator("off@example.com", ["beauty"], active=False)
    new = add_creator("new@example.com", ["beauty"], onboarded=False)
    r = matcher().run(now=NOW)
    assert r.creators_selected == 1 and not leads_of(off) and not leads_of(new)


def test_audience_requirement_from_evidence():
    w = beauty_world()
    eid = add_event(w["brands"]["glowleaf"], "Glowleaf seeks large skincare creators", signal="public_creator_recruitment",
                    min_audience=1_000_000, articles=[article("Glowleaf seeks large skincare creators", None, days_ago(1))])
    matcher().run(now=NOW)
    assert lead_by_event(w["creator"], eid) is None


# ------------------------------------------------------------------------------- runs, failures, lock
def test_matching_run_history_recorded():
    beauty_world()
    r = matcher().run(now=NOW, trigger="manual")
    with S() as s:
        run = s.get(MatchingRun, r.run_id)
        assert run.status == "completed" and run.finished_at and run.duration_ms >= 0
        assert run.creators_selected == 1 and run.leads_created == 3 and run.excluded_ineligible == 3
        assert run.scoring_version == "m15.2" and run.embedding_version_id == 50 and run.error_summary is None


def test_one_creator_failure_does_not_stop_run(monkeypatch):
    w = beauty_world()
    other = add_creator("tech@example.com", ["technology"])
    from app.matching import service as svc

    real = svc.MatchingService.upsert_leads

    def flaky(self, s, creator_id, *a, **kw):
        if creator_id == w["creator"]:
            raise RuntimeError("simulated failure with private text that must not be logged")
        return real(self, s, creator_id, *a, **kw)

    monkeypatch.setattr(svc.MatchingService, "upsert_leads", flaky)
    r = matcher().run(now=NOW)
    assert r.status == "partial" and r.failures == 1 and r.creators_processed == 1
    assert leads_of(other) and not leads_of(w["creator"])
    with S() as s:
        assert s.get(MatchingRun, r.run_id).error_summary == "creator: RuntimeError"
    monkeypatch.setattr(svc.MatchingService, "upsert_leads", real)
    assert matcher().run(now=NOW).status == "completed" and leads_of(w["creator"])  # recovery


def test_event_scoped_run():
    w = beauty_world()
    r = matcher().run(now=NOW, event_ids=[w["events"]["glow_launch"]])
    assert [x["event_id"] for x in leads_of(w["creator"])] == [w["events"]["glow_launch"]]
    assert r.leads_created == 1


def _settings():
    import os
    return MatchingSettings(database_url=os.environ["DATABASE_URL"], query_embedding_url="")


def test_worker_once_and_lock_prevents_overlap():
    w = beauty_world()
    stop = threading.Event()
    assert matching_worker.run(_settings(), once=True, stop=stop, embedder=embedder()) == 0
    assert leads_of(w["creator"])
    engine = create_engine(normalize_database_url(_settings().database_url))
    with engine.connect() as conn:
        assert conn.scalar(text("SELECT pg_try_advisory_lock(:k)"), {"k": MATCHING_LOCK_KEY})
        conn.commit()
        try:
            assert matching_worker.run(_settings(), once=True, stop=stop, embedder=embedder()) == 75
        finally:
            conn.execute(text("SELECT pg_advisory_unlock(:k)"), {"k": MATCHING_LOCK_KEY})
            conn.commit()
    engine.dispose()
    with S() as s:
        assert s.query(MatchingRun).count() == 1  # the locked attempt recorded nothing


def test_worker_cli_arguments():
    with pytest.raises(SystemExit):
        matching_worker.main(["--creator-id", str(uuid.uuid4())])  # requires --once


def test_pending_embeddings_scoped_to_ids():
    w = beauty_world()
    with S() as s:
        from app.embeddings.versions import get_active
        v = get_active(s)
        assert [i.entity_id for i in pending(s, "creators", v, [w["creator"]])] == [w["creator"]]
        assert pending(s, "creators", v, [uuid.uuid4()]) == []
    assert source()
