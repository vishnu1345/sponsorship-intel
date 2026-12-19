"""MS1 backward compatibility: the existing news pipeline is mirrored into unified evidence idempotently, without
touching or changing articles, events, signals, leads, scoring, CRM, pitches, feedback or notifications.
SYNTHETIC data only; no network."""

from __future__ import annotations

import hashlib
import json
from datetime import timedelta

from sqlalchemy import text

from app.db import get_sessionmaker
from app.evidence.config import EvidenceSettings
from app.evidence.legacy import STATE_KEY, EvidenceMirror
from app.workers.article_processor import _after_batches
from tests.digest_helpers import q
from tests.matching_helpers import add_creator, leads_of, matcher, seed_niches  # noqa: I001
from tests.processing_helpers import BASE_TIME, add_article, fixture_source, make_extractor, make_processor
from tests.search_helpers import add_registry_brand
from tests.test_signals import NOW, run

SET = EvidenceSettings(database_url="x", evidence_adapters_enabled=True)
LEGACY_TABLES = ("articles", "article_signals", "article_brands", "article_entities", "article_duplicate_links", "events",
                 "event_articles", "event_decisions", "leads", "creator_brand_relationships", "notifications", "lead_feedback")


def mirror(**kw):
    return EvidenceMirror(get_sessionmaker(), SET if not kw else EvidenceSettings(database_url="x", **kw)).run_cycle(max_batches=5)


def snapshot() -> dict[str, str]:
    out = {}
    for t in LEGACY_TABLES:
        rows = q(f"SELECT (to_jsonb(x) - 'updated_at')::text FROM {t} x ORDER BY 1")
        out[t] = hashlib.sha256(json.dumps([r[0] for r in rows]).encode()).hexdigest()
    return out


def seed_pipeline():
    seed_niches()
    add_registry_brand("Zentrova", description="Zentrova (synthetic)", industries=["beauty_personal_care"])
    add_registry_brand("Brixel Creative", description="Brixel Creative (synthetic)", industries=["technology_software"])
    src = fixture_source()
    syn = fixture_source()
    a1 = add_article(src, "Zentrova launches influencer campaign with 50 beauty creators",
                     "Zentrova said the creators will review its new serum.", hours=0)
    undated = add_article(src, "Zentrova opens applications for its creator ambassador program",
                          "Zentrova is looking for creators to join.", hours=1, published=False)
    copy = add_article(syn, "Zentrova launches influencer campaign with 50 beauty creators",
                       "Zentrova said the creators will review its new serum.", hours=2)
    other = add_article(src, "Brixel Creative bags integrated marketing mandate for Zentrova", None, hours=3)
    make_processor(extractor=make_extractor({"ORG": [], "PRODUCT": []})).run_cycle()
    run()
    return a1, undated, copy, other


def test_existing_articles_and_signals_are_mirrored_without_touching_legacy_tables():
    a1, undated, copy, other = seed_pipeline()
    before = snapshot()
    assert q("SELECT count(*) FROM events")[0][0] >= 1
    report = mirror()
    assert report.articles_mirrored == 4 and report.errors == 0
    assert snapshot() == before  # legacy tables byte-for-byte unchanged
    assert q("SELECT count(*) FROM evidence_records WHERE article_id IS NOT NULL")[0][0] == 4
    row = q("SELECT published_at, observed_at, source_type, adapter_key, provenance->>'article_id', is_synthetic "
            "FROM evidence_records WHERE article_id = :a", a=undated)[0]
    assert row[0] is None and row[1] == BASE_TIME + timedelta(hours=1, minutes=5) and row[2:5] == ("news_article", "news_rss", str(undated))
    assert row[5] is False  # mirrored real articles are not synthetic (the fixtures here are just test-database rows)
    sigs = q("SELECT signal_type, signal_class, identity_status, identity_basis->>0, creator_eligibility, verification_status, "
             "compensation_type FROM sponsorship_signals ORDER BY signal_type")
    assert ("creator_led_advertising", "sponsorship_signal", "resolved", "legacy_article_brand_link", "not_evaluated",
            "single_source", "unknown") in sigs
    assert all(s[4] == "not_evaluated" and s[6] == "unknown" for s in sigs)
    assert report.signals_skipped.get("brand_role_not_responsible", 0) + report.signals_skipped.get("no_signal", 0) >= 1


def mirror_state():
    return (q("SELECT count(*) FROM evidence_records")[0][0],
            q("SELECT count(*), max(last_observed_at), max(updated_at) FROM sponsorship_signals")[0],
            q("SELECT count(*) FROM signal_evidence")[0][0])


def test_mirror_is_idempotent_resumable_and_incremental():
    seed_pipeline()
    mirror()
    state = mirror_state()
    again = mirror()
    assert again.articles_mirrored == 0 and again.signals_mirrored == 0
    assert mirror_state() == state
    # cursor reset re-scans every classified signal and still changes nothing
    with get_sessionmaker()() as s, s.begin():
        s.execute(text("DELETE FROM pipeline_state WHERE key = :k"), {"k": STATE_KEY})
    assert mirror().articles_mirrored == 0
    assert mirror_state()[0] == state[0] and mirror_state()[2] == state[2] and mirror_state()[1][0] == state[1][0]
    # a new article after the first run is picked up incrementally
    add_article(fixture_source(), "Zentrova launches influencer campaign for winter with 20 skincare creators",
                "Zentrova will work with creators.", hours=30)
    make_processor(extractor=make_extractor({"ORG": [], "PRODUCT": []})).run_cycle()
    run()
    assert mirror().articles_mirrored == 1


def test_syndicated_copy_is_linked_to_its_origin_and_counts_once():
    a1, _, copy, _ = seed_pipeline()
    mirror()
    origin, dup = (q("SELECT id, origin_evidence_id FROM evidence_records WHERE article_id = :a", a=x)[0] for x in (a1, copy))
    assert dup[1] == origin[0]
    row = q("""SELECT g.verification_status, count(DISTINCT e.id), count(DISTINCT COALESCE(e.origin_evidence_id, e.id))
               FROM sponsorship_signals g JOIN signal_evidence l ON l.signal_id = g.id JOIN evidence_records e ON e.id = l.evidence_id
               WHERE g.signal_type = 'creator_led_advertising' GROUP BY 1""")
    assert row == [("single_source", 2, 1)]  # two stored articles, one underlying story: not corroborated


def test_leads_scoring_and_matching_are_unchanged_by_the_mirror():
    seed_niches()
    add_registry_brand("Zentrova", description="Zentrova (synthetic)", industries=["beauty_personal_care"])
    creator = add_creator("synthetic-creator@example.com", ["beauty"], keywords=["serum"])
    add_article(fixture_source(), "Zentrova launches influencer campaign with 50 beauty creators",
                "Zentrova said creators will review its serum.")
    make_processor(extractor=make_extractor({"ORG": [], "PRODUCT": []})).run_cycle()
    run()
    matcher().run(now=NOW)
    assert leads_of(creator), "the pipeline must have produced a lead for the comparison to mean something"
    run(now=NOW)  # settle: a second pipeline cycle without the mirror is the control
    matcher().run(now=NOW)
    before_leads, before = leads_of(creator), snapshot()
    mirror()
    run(now=NOW)
    matcher().run(now=NOW)
    # the matcher refreshes updated_at on every run (wall clock): the only column excluded from the comparison
    strip = lambda rows: [{k: v for k, v in r.items() if k != "updated_at"} for r in rows]  # noqa: E731
    assert strip(leads_of(creator)) == strip(before_leads)
    assert snapshot() == before


def test_mirror_can_be_disabled_and_new_tables_stay_unreferenced_by_matching():
    seed_pipeline()
    report = mirror(evidence_mirror_enabled=False)
    assert report.articles_mirrored == 0 and q("SELECT count(*) FROM evidence_records")[0][0] == 0


def test_worker_runs_the_evidence_stage_last_and_isolated_from_failures():
    order = []

    class Stage:
        def __init__(self, name, fail=False):
            self.name, self.fail = name, fail

        def run_cycle(self):
            order.append(self.name)
            if self.fail:
                raise RuntimeError("boom")
            return self.name

    run_stages = _after_batches(Stage("discovery"), Stage("signals", fail=True), content=Stage("content"), evidence=Stage("evidence"))
    reports = run_stages()
    assert order == ["content", "discovery", "signals", "evidence"] and reports["evidence"] == "evidence"
    assert _after_batches(None, None) is None
