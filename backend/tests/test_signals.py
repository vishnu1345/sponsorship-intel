"""Phase 15B: signal classification, brand roles, single-source events, syndication/dedup, automatic eligibility,
manual overrides, LLM fallback, matching integration, worker and admin observability.
SYNTHETIC data only (invented brands, example.com URLs); no network, no real models."""

from __future__ import annotations

import os
import threading
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import text

from app.agents.llm import LLMError
from app.agents.llm.mock import MockProvider
from app.agents.llm.mock import text as llm_text
from app.db import get_engine, get_sessionmaker
from app.signals.config import EligibilityPolicy, SignalSettings
from app.signals.eligibility import EventEvidence, MemberEvidence, decide
from app.signals.llm import classify_with_llm, locate_quote
from app.signals.rules import BrandForms, classify, extract_dates, resolve_article_roles
from app.signals.service import SIGNALS_LOCK_KEY, SignalService, override_event
from tests.conftest import csrf_headers
from tests.digest_helpers import q
from tests.matching_helpers import add_creator, leads_of, matcher, seed_niches
from tests.processing_helpers import BASE_TIME, add_article, fixture_source, make_extractor, make_processor
from tests.search_helpers import add_registry_brand

NOW = BASE_TIME + timedelta(days=2)


def settings(**over) -> SignalSettings:
    return SignalSettings(**({"database_url": os.environ["DATABASE_URL"], "signals_llm_provider": "off",
                              "signals_retry_backoff_seconds": 0} | over))


def service(**kw) -> SignalService:
    llm = kw.pop("llm", False)
    return SignalService(get_sessionmaker(), settings(**kw.pop("settings", {})), llm=llm, **kw)


def run(**kw):
    return service(**{k: v for k, v in kw.items() if k != "now"}).run_cycle(now=kw.get("now", NOW))


def brand(name: str, industries=("beauty_personal_care",), **kw) -> uuid.UUID:
    return add_registry_brand(name, description=f"{name} (synthetic)", industries=list(industries), **kw)


def process(*articles, src=None) -> list[uuid.UUID]:
    src = src or fixture_source()
    ids = [add_article(src, t, s, hours=i) for i, (t, s) in enumerate(articles)]
    make_processor(extractor=make_extractor({"ORG": [], "PRODUCT": []})).run_cycle()
    return ids


def events():
    return q("SELECT b.name, e.status, e.origin, e.signal_type, e.review_source, e.evidence_confidence, "
             "e.decision_reasons FROM events e JOIN brands b ON b.id = e.brand_id ORDER BY b.name, e.first_seen_at")


def bf(name, *aliases) -> BrandForms:
    return BrandForms(name, (name, *aliases))


def cls(title, summary=None, name="Zentrova", others=(), source="Synthetic Wire", published=BASE_TIME):
    return classify(title, summary, bf(name), [bf(o) for o in others], source_name=source, published_at=published)


# ------------------------------------------------------------------------------------------------ rules (pure)
@pytest.mark.parametrize("title,summary,expected", [
    ("Zentrova ropes in actor Mira Kapoor as brand ambassador", None,
     ("marketing_campaign", "ambassador", "strong", "primary", False)),
    ("Zentrova invites creators to apply for its summer creator programme", None,
     ("public_creator_recruitment", "open_call", "strong", "primary", True)),
    ("Zentrova launches influencer campaign with 50 beauty creators", None,
     ("influencer_campaign", "influencer_campaign", "strong", "primary", False)),
    ("Zentrova launches vitamin C serum range", None, ("product_launch", "launch", "strong", "primary", False)),
    ("Zentrova to invest ₹200 crore in new Pune plant", None,
     ("funding_announcement", "investment", "moderate", "primary", False)),
    ("Zentrova introduces new tagline for its skincare range", None,
     ("marketing_campaign", "rebrand", "moderate", "primary", False)),
    ("Zentrova Diwali sale returns with festive discounts", None,
     ("seasonal_promotion", "sale", "strong", "primary", False)),
    ("Markets weigh beauty demand", "Zentrova launched a serum range last year, the report said.",
     ("product_launch", "launch", "moderate", "primary", False)),
])
def test_signal_types_and_strength(title, summary, expected):
    c = cls(title, summary)
    assert (c.signal_type, c.subtype, c.strength, c.brand_role, c.explicit_open_call) == expected
    assert c.quote and (c.quote in title or c.quote in (summary or ""))


@pytest.mark.parametrize("title,reason", [
    ("Zentrova appoints Dravik Rao as Chief Marketing Officer", "appointment_or_executive_move"),
    ("Dravik Rao joins Zentrova as Head of Brand", "appointment_or_executive_move"),
    ("Zentrova shares fall after quarterly results", "corporate_news"),
])
def test_appointments_and_corporate_news_are_not_signals(title, reason):
    c = cls(title)
    assert c.signal_type is None and reason in c.reasons and not c.meaningful


def test_commentary_is_capped_and_weak_mentions_flagged_uncertain():
    c = cls("How Zentrova built its creator playbook", "Zentrova launched an influencer campaign with creators.")
    assert c.signal_type == "influencer_campaign" and c.strength == "moderate"
    assert "commentary_or_interview_capped" in c.reasons
    weak = cls("Zentrova marketing chief talks consumer trust", None)
    assert weak.signal_type is None and weak.strength == "weak" and weak.uncertain


def test_roles_agency_publisher_partner_parent_venue_and_sponsor():
    title = "Brixel Creative bags integrated marketing mandate for Zentrova"
    agency, client = cls(title, name="Brixel Creative", others=["Zentrova"]), cls(title, others=["Brixel Creative"])
    assert agency.brand_role == "agency" and agency.signal_type is None
    assert (client.signal_type, client.subtype, client.strength, client.brand_role) == \
        ("marketing_campaign", "agency_mandate", "moderate", "primary")
    assert cls("Zentrova Times wins award", name="Zentrova Times", source="Zentrova Times").brand_role == "publisher"
    partner_title = "Zentrova partners with Quillora on festive gifting boxes"
    assert cls(partner_title, others=["Quillora"]).brand_role == "primary"
    assert cls(partner_title, name="Quillora", others=["Zentrova"]).brand_role == "partner"
    venue = cls("Velmora launches new SUV at the Kestrel Arena event", name="Kestrel Arena", others=["Velmora"])
    assert venue.brand_role == "venue"
    t = "Quillora signs Ria Sen as brand ambassador for Velmora"
    results = {"q": cls(t, name="Quillora", others=["Velmora"]), "v": cls(t, name="Velmora", others=["Quillora"])}
    resolve_article_roles(results)
    assert results["v"].brand_role == "primary" and results["q"].brand_role == "parent"
    s = "Sporting Club Kestrel onboards Velmora as official AI partner for the season"
    sponsor = {"club": cls(s, name="Sporting Club Kestrel", others=["Velmora"]),
               "v": cls(s, name="Velmora", others=["Sporting Club Kestrel"])}
    resolve_article_roles(sponsor)
    assert sponsor["v"].subtype == "sponsorship" and sponsor["v"].brand_role == "primary"
    assert sponsor["club"].brand_role == "partner"
    co = cls("Nordhaven and Zentrova bring joint skincare brand to India", others=["Nordhaven"])
    assert co.brand_role == "co_primary" and co.meaningful
    incidental = cls("Quillora launches lipstick range", "Shoppers compared it with Zentrova.", others=["Quillora"])
    assert incidental.signal_type is None and incidental.brand_role == "incidental"


@pytest.mark.parametrize("title,summary,audience,relevance", [
    ("Zentrova launches AI tools for marketers and agencies", None, "business", "plausible"),
    ("Zentrova introduces analytics platform for brands", None, "business", "plausible"),
    ("Zentrova adds AI tools for brands", "The tools help marketers reach more customers and consumers.", "business",
     "plausible"),
    ("Zentrova launches shopping app for consumers and tools for retailers", None, "mixed", "plausible"),
    ("Zentrova launches vitamin C serum range", "Available on its online store for shoppers.", "consumer",
     "plausible"),
    ("Zentrova ropes in actor Mira Kapoor as brand ambassador", None, "consumer", "direct"),
    ("Zentrova launches campaign with 30 creators for its festive range", None, "consumer", "direct"),
    ("Zentrova launches new repair programme for its phones", None, "unknown", "unlikely"),
    ("Zentrova rolls out new features limiting teenagers' screen time", None, "unknown", "unlikely"),
    ("Zentrova partners with Quillora to develop high-efficiency solar panels", None, "business", "unlikely"),
    ("Zentrova to invest ₹500 crore in new manufacturing plant", None, "business", "unlikely"),
])
def test_audience_and_marketing_relevance(title, summary, audience, relevance):
    c = cls(title, summary, others=["Quillora"])
    assert c.signal_type is not None
    assert (c.features["audience"], c.features["marketing_relevance"]) == (audience, relevance), c.features


def test_explicit_dates_only():
    ref = datetime(2026, 10, 1, tzinfo=UTC)
    assert extract_dates("The sale runs from October 20 to November 5", ref) == \
        (datetime(2026, 10, 20, tzinfo=UTC), datetime(2026, 11, 5, tzinfo=UTC))
    assert extract_dates("Applications close on 15 January", ref) == (None, datetime(2027, 1, 15, tzinfo=UTC))
    assert extract_dates("Zentrova will launch the range in India on December 17", ref)[0] == \
        datetime(2026, 12, 17, tzinfo=UTC)
    assert extract_dates("Zentrova launched a range this year", ref) == (None, None)


# ------------------------------------------------------------------------------------------- eligibility (pure)
def member(**kw) -> MemberEvidence:
    base = dict(article_id=uuid.uuid4(), published_at=BASE_TIME, story_key=f"article:{uuid.uuid4()}",
                publisher=f"source:{uuid.uuid4()}", classified=True, signal_type="marketing_campaign",
                strength="strong", brand_role="primary", method="rule", quote="Zentrova launches campaign",
                quote_field="title", explicit_open_call=False, brand_named=True, event_date=None, expires_at=None)
    return MemberEvidence(**(base | kw))


def evidence(*members, active=True, provisional=False, conflicts=()) -> EventEvidence:
    return EventEvidence(uuid.uuid4(), active, provisional, tuple(conflicts), tuple(members))


P = EligibilityPolicy()


def test_single_strong_source_is_enough_and_moderate_needs_independent_corroboration():
    d = decide(evidence(member()), P, NOW)
    assert (d.status, d.confidence, d.reasons[0]) == ("accepted", "high", "strong_single_source")
    one = decide(evidence(member(strength="moderate")), P, NOW)
    assert one.status == "candidate" and "single_source_moderate_signal" in one.reasons and one.confidence == "low"
    story = "article:same"
    syndicated = decide(evidence(member(strength="moderate", story_key=story),
                                 member(strength="moderate", story_key=story)), P, NOW)
    assert syndicated.status == "candidate" and syndicated.independent_stories == 1  # copies count once
    two = decide(evidence(member(strength="moderate"), member(strength="moderate")), P, NOW)
    assert (two.status, two.confidence, two.reasons[0]) == ("accepted", "medium", "corroborated")


def test_pending_and_rejected_reasons():
    assert decide(evidence(member(classified=False)), P, NOW) is None
    assert decide(evidence(member(), provisional=True), P, NOW).status == "accepted"
    unnamed = decide(evidence(member(brand_named=False), provisional=True), P, NOW)
    assert unnamed.reasons == ["provisional_identity_unconfirmed"]
    dup = decide(evidence(member(), conflicts=["Zentrova Foods"]), P, NOW)
    assert dup.status == "candidate" and dup.reasons == ["suspected_duplicate_brand:Zentrova Foods"]
    assert decide(evidence(member(method="llm", strength="moderate")), P, NOW).reasons[:1] == ["llm_only_single_source"]
    funding = decide(evidence(member(signal_type="funding_announcement", strength="moderate")), P, NOW)
    assert "context_signal_needs_corroboration" in funding.reasons
    assert decide(evidence(member(), active=False), P, NOW).reasons == ["brand_inactive"]
    agency = decide(evidence(member(signal_type=None, strength="none", brand_role="agency")), P, NOW)
    assert agency.status == "rejected" and agency.reasons == ["brand_not_responsible", "role_agency"]
    weak = decide(evidence(member(signal_type=None, strength="weak", reasons=("no_signal_pattern",))), P, NOW)
    assert weak.status == "rejected" and weak.reasons[0] == "no_meaningful_signal"
    assert decide(evidence(member(expires_at=NOW - timedelta(days=1))), P, NOW).reasons == ["expired"]
    old = decide(evidence(member(published_at=NOW - timedelta(days=P.max_evidence_age_days + 1))), P, NOW)
    assert old.status == "rejected" and old.reasons == ["stale_evidence"]
    assert P.version != EligibilityPolicy(max_evidence_age_days=10).version
    b2b = decide(evidence(member(audience="business", marketing_relevance="plausible")), P, NOW)
    assert b2b.status == "accepted" and b2b.audience == "business"  # audience-aware matching, no blanket hold
    ops = decide(evidence(member(marketing_relevance="unlikely", relevance_cues={"operational": ["repair"]})), P, NOW)
    assert ops.status == "rejected" and ops.reasons == ["not_creator_marketing_activity", "operational:repair"]
    mixed = decide(evidence(member(marketing_relevance="unlikely"), member(marketing_relevance="direct")), P, NOW)
    assert mixed.status == "accepted" and mixed.marketing_relevance == "direct"


# ------------------------------------------------------------------------------------------------- LLM (pure)
def test_llm_output_is_validated_against_vocabulary_and_verbatim_quote():
    title, summary = "Zentrova steps up summer push", "Zentrova is working with   200 creators on a summer drive."
    ok = MockProvider([llm_text('{"signal_type": "influencer_campaign", "brand_role": "primary", '
                                '"evidence_quote": "Zentrova is working with 200 creators on a summer drive.", '
                                '"explicit_open_call": false}')])
    r = classify_with_llm(ok, "Zentrova", ("Zentrova",), title, summary, 10)
    assert r["signal_type"] == "influencer_campaign" and r["quote_field"] == "summary"
    assert r["quote"] == "Zentrova is working with   200 creators on a summer drive."  # exact stored text
    invented = MockProvider([llm_text('{"signal_type": "influencer_campaign", "brand_role": "primary", '
                                      '"evidence_quote": "Zentrova signs 500 creators", "explicit_open_call": true}')])
    assert classify_with_llm(invented, "Zentrova", ("Zentrova",), title, summary, 10)["invalid"] == "quote_not_verbatim"
    bad = MockProvider([llm_text('{"signal_type": "sponsorship_confirmed", "brand_role": "owner", '
                                 '"evidence_quote": "x", "explicit_open_call": true}')])
    assert classify_with_llm(bad, "Zentrova", ("Zentrova",), title, summary, 10)["invalid"] == "outside_vocabulary"
    assert locate_quote("too short", title, summary) is None


# ------------------------------------------------------------------------------------------------ pipeline (DB)
def test_single_source_event_is_created_classified_and_accepted_automatically():
    seed_niches()
    zid = brand("Zentrova")
    (a1,) = process(("Zentrova launches influencer campaign with 50 beauty creators",
                     "Zentrova said the creators will review its new serum."))
    report = run()
    assert report.status == "ok" and report.events_created == 1 and report.accepted == 1
    assert events() == [("Zentrova", "accepted", "single_source", "influencer_campaign", "auto_policy", "high",
                         ["strong_single_source", "influencer_campaign:primary", "relevance:direct",
                          "audience:consumer"])]
    row = q("SELECT observed_fact, brand_role, classification_method, policy_version, reviewed_at IS NOT NULL "
            "FROM events")[0]
    assert row == ("Zentrova launches influencer campaign with 50 beauty creators", "primary", "rule",
                   P.version, True)
    assert q("SELECT status, actor, previous_status FROM event_decisions") == [("accepted", "pipeline", "candidate")]
    assert q("SELECT article_id, brand_id FROM event_articles") == [(a1, zid)]
    assert q("SELECT kind, params->>'trigger' FROM admin_jobs") == [("rescore", "event_signals")]
    assert report.rescore_queued


def test_weak_mentions_appointments_and_agencies_create_no_opportunity():
    brand("Zentrova")
    brand("Brixel Creative", industries=("technology_software",))
    process(("Zentrova appoints Dravik Rao as Chief Marketing Officer", None),
            ("Brixel Creative bags integrated marketing mandate for Zentrova", None))
    run()
    roles = q("SELECT b.name, x.signal_type, x.strength, x.brand_role FROM article_signals x "
              "JOIN brands b ON b.id = x.brand_id ORDER BY b.name, x.strength")
    assert ("Brixel Creative", None, "none", "agency") in roles
    assert ("Zentrova", "marketing_campaign", "moderate", "primary") in roles  # client of the agency mandate
    assert ("Zentrova", None, "none", "incidental") in roles  # appointment: no activity to own
    # only the client's moderate signal becomes an event, and it stays pending (one source)
    assert events() == [("Zentrova", "candidate", "single_source", "marketing_campaign", "auto_policy", "low",
                         ["single_source_moderate_signal"])]
    assert q("SELECT count(*) FROM admin_jobs")[0][0] == 0  # nothing accepted: no rescore needed


def test_syndicated_copies_join_one_event_and_count_once():
    brand("Zentrova")
    title, summary = "Zentrova ropes in actor Mira Kapoor as brand ambassador", "The actor will front its serum range."
    src_a = fixture_source()
    from tests.matching_helpers import source

    a1 = add_article(src_a, title, summary, hours=0)
    a2 = add_article(source("SYNTHETIC wire copy"), title, summary, hours=1)  # same content hash, other publisher
    make_processor(extractor=make_extractor({"ORG": [], "PRODUCT": []})).run_cycle()
    run()
    assert q("SELECT count(*) FROM events")[0][0] == 1
    assert sorted(r[0] for r in q("SELECT article_id FROM event_articles")) == sorted([a1, a2])
    assert events()[0][1] == "accepted" and events()[0][6][0] == "strong_single_source"  # one story, not corroboration


def test_distinct_activities_make_distinct_events_and_reruns_are_idempotent():
    brand("Zentrova")
    process(("Zentrova ropes in actor Mira Kapoor as brand ambassador", None),
            ("Zentrova Diwali sale returns with festive discounts on lipsticks", None))
    run()
    assert sorted(r[3] for r in events()) == ["marketing_campaign", "seasonal_promotion"]
    snapshot = lambda: [q(f"SELECT count(*) FROM {t}")[0][0] for t in (  # noqa: E731
        "article_signals", "events", "event_articles", "event_decisions")]
    before = snapshot()
    for _ in range(2):
        r = run()
        assert r.classified == 0 and r.events_created == 0 and r.decisions_changed == 0
    assert snapshot() == before
    reclass = service().run_cycle(reclassify=True, now=NOW)
    assert reclass.classified == 2 and reclass.decisions_changed == 0 and snapshot() == before


def test_suspected_duplicate_brands_stay_pending():
    brand("Hungara")
    brand("Hungara Digital Media")
    process(("Hungara introduces BrandLore platform for marketers",
             "Hungara Digital Media has launched BrandLore, a brand storytelling platform."))
    run()
    rows = events()
    assert {r[0] for r in rows} == {"Hungara", "Hungara Digital Media"}
    assert all(r[1] == "candidate" and r[6][0].startswith("suspected_duplicate_brand:") for r in rows)


def test_provisional_brand_qualifies_when_named_in_its_evidence():
    from app.models import Brand

    zid = brand("Zentrova")
    with get_sessionmaker()() as s, s.begin():
        s.get(Brand, zid).verification_state = "provisional"
        s.get(Brand, zid).discovery_method = "auto"
    process(("Zentrova ropes in actor Mira Kapoor as brand ambassador", None))
    run()
    assert events()[0][1] == "accepted"


def test_expired_and_stale_evidence_are_rejected():
    brand("Zentrova")
    process(("Zentrova invites creators to apply for its creator programme by December 11", None))
    run()
    assert events()[0][1:4] == ("rejected", "single_source", "public_creator_recruitment")
    assert events()[0][6] == ["expired"]
    assert q("SELECT expires_at::date FROM events")[0][0].isoformat() == "2026-12-11"
    brand("Quillora")
    process(("Quillora ropes in actor Ria Sen as brand ambassador", None))
    run(now=NOW + timedelta(days=60))
    assert [r[1:] for r in events() if r[0] == "Quillora"][0][-1] == ["stale_evidence"]


def test_manual_decisions_are_sticky_and_reconsider_returns_to_policy():
    from app.matching.review import reject_event

    brand("Zentrova")
    process(("Zentrova ropes in actor Mira Kapoor as brand ambassador", None))
    run()
    eid = q("SELECT id FROM events")[0][0]
    with get_sessionmaker()() as s:
        reject_event(s, eid, notes="not a creator opportunity")
    service().run_cycle(reclassify=True, now=NOW)
    assert q("SELECT status, review_source FROM events") == [("rejected", "manual")]
    with get_sessionmaker()() as s:
        override_event(s, eid, "reconsider", "admin:test")
        s.commit()
    run()
    assert q("SELECT status, review_source FROM events") == [("accepted", "auto_policy")]
    actors = [r[0] for r in q("SELECT actor FROM event_decisions ORDER BY created_at")]
    assert actors == ["pipeline", "reviewer", "admin:test", "pipeline"]


def test_unlinked_evidence_is_re_evaluated():
    from app.models import Brand
    from app.processing.linking import relink

    zid = brand("Zentrova")
    process(("Zentrova ropes in actor Mira Kapoor as brand ambassador", None))
    run()
    with get_sessionmaker()() as s, s.begin():
        s.get(Brand, zid).is_active = False
    relink(get_sessionmaker(), max_articles=100, event_window_hours=72)
    r = run()
    assert r.pairs_removed == 1
    assert q("SELECT status, decision_reasons FROM events") == [("rejected", ["no_linked_evidence"])]


def test_llm_fallback_for_uncertain_pairs_and_unavailable_provider():
    brand("Zentrova")
    process(("Zentrova marketing chief talks consumer trust",
             "She said Zentrova will rely more on creators this summer."))
    down = MockProvider([LLMError("cannot reach Ollama", transient=True)] * 5)
    r1 = run(settings={"signals_llm_provider": "ollama", "signals_llm_max_attempts": 2}, llm=down)
    assert r1.llm_failures == 1 and r1.events_created == 0
    row = q("SELECT needs_classification, strength, features->'llm'->>'status' FROM article_signals")[0]
    assert row == (True, "weak", "error")  # rule result stored; one bounded retry pending
    r2 = run(settings={"signals_llm_provider": "ollama", "signals_llm_max_attempts": 2}, llm=down)
    assert r2.llm_failures == 1
    assert q("SELECT needs_classification FROM article_signals")[0][0] is False  # gave up after 2 attempts
    # a working provider later (classification version unchanged): a reclassify job may use it
    from app import providers

    providers.reset_gates()  # "later": the provider gate's cooldown has elapsed (Phase 15D)
    ok = MockProvider([llm_text('{"signal_type": "influencer_campaign", "brand_role": "primary", "evidence_quote": '
                                '"She said Zentrova will rely more on creators this summer.", '
                                '"explicit_open_call": false}')])
    r3 = SignalService(get_sessionmaker(), settings(signals_llm_provider="ollama"), llm=ok).run_cycle(
        reclassify=True, now=NOW)
    assert r3.llm_calls == 1 and r3.events_created == 1
    assert q("SELECT method, strength, quote_field FROM article_signals") == [("llm", "moderate", "summary")]
    assert events()[0][1] == "candidate" and "llm_only_single_source" in events()[0][6]
    r4 = SignalService(get_sessionmaker(), settings(signals_llm_provider="ollama"), llm=MockProvider([])).run_cycle(
        reclassify=True, now=NOW)
    assert r4.llm_calls == 0 and r4.llm_cache_hits == 1  # cached decision, no second model call


def test_cycle_lock_and_failure_isolation(monkeypatch):
    brand("Zentrova")
    process(("Zentrova ropes in actor Mira Kapoor as brand ambassador", None))
    with get_engine().connect() as conn:
        conn.execute(text("SELECT pg_advisory_lock(:k)"), {"k": SIGNALS_LOCK_KEY})
        try:
            assert run().status == "busy"
        finally:
            conn.execute(text("SELECT pg_advisory_unlock(:k)"), {"k": SIGNALS_LOCK_KEY})
            conn.commit()
    from app.signals import service as svc_mod

    monkeypatch.setattr(svc_mod, "classify", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom")))
    r = run()
    assert r.classify_failures == 1 and r.status == "ok"
    assert q("SELECT attempts, last_error LIKE 'RuntimeError%' FROM article_signals") == [(1, True)]
    monkeypatch.undo()
    assert run().accepted == 1  # retried after backoff (0 s in tests)


# ------------------------------------------------------------------------------------------------ matching
def test_end_to_end_lead_for_relevant_creator_only_and_no_duplicates(make_client):
    from app.matching.review import reject_event

    seed_niches()
    brand("Zentrova")
    beauty = add_creator("beauty@example.com", ["beauty"], keywords=["serum"])
    tech = add_creator("tech@example.com", ["technology"])
    process(("Zentrova launches influencer campaign with 50 beauty creators",
             "Zentrova said the creators will review its new vitamin C serum."))
    run()
    now = BASE_TIME + timedelta(days=3)
    matcher().run(now=now)
    leads = leads_of(beauty)
    assert len(leads) == 1 and leads[0]["status"] == "active" and leads_of(tech) == []
    texts = [e["text"] for e in leads[0]["score_breakdown"]["explanations"]]
    assert any("Selected automatically from the evidence (evidence confidence: high)" in t for t in texts)
    matcher().run(now=now)
    assert len(leads_of(beauty)) == 1  # re-scored, not duplicated
    eid = q("SELECT id FROM events")[0][0]
    with get_sessionmaker()() as s:
        reject_event(s, eid)
    matcher().run(now=now)
    assert leads_of(beauty)[0]["status"] == "withdrawn"


def test_inferred_industry_counts_less_than_curated():
    from app.matching.config import DEFAULT_CONFIG
    from app.matching.scoring import CreatorFacts, EventFacts, Similarities, Taxonomy, compatibility_score

    def facts(inferred):
        return EventFacts(uuid.uuid4(), uuid.uuid4(), "Zentrova", True, {"beauty_personal_care": "Beauty"},
                          frozenset(), "accepted", "single_source", "marketing_campaign", "t", None, (), NOW, None,
                          None, None, False, False, None, (), inferred_industries=frozenset(inferred))
    creator = CreatorFacts(uuid.uuid4(), ("beauty",), (), frozenset(), {}, 1000)
    curated = compatibility_score(creator, facts(()), Similarities(), Taxonomy(), DEFAULT_CONFIG)
    inferred = compatibility_score(creator, facts({"beauty_personal_care"}), Similarities(), Taxonomy(), DEFAULT_CONFIG)
    assert curated.features["category"]["value"] == 100.0
    assert inferred.features["category"]["value"] == 60.0 and inferred.features["category"]["industry_inferred"]


# ------------------------------------------------------------------------------------------------ worker + admin
def test_article_processor_runs_signals_after_discovery():
    from app.brand_discovery.config import BrandDiscoverySettings
    from app.workers import article_processor
    from tests.processing_helpers import HashingEmbeddingProvider
    from tests.processing_helpers import settings as proc_settings

    brand("Zentrova")
    add_article(fixture_source(), "Zentrova ropes in actor Mira Kapoor as brand ambassador", hours=24)
    loader = lambda s, v: (HashingEmbeddingProvider(), make_extractor({"ORG": [], "PRODUCT": []}))  # noqa: E731
    disc = BrandDiscoverySettings(database_url=os.environ["DATABASE_URL"], brand_enrichment_llm_provider="off")
    assert article_processor.run(proc_settings(), once=True, stop=threading.Event(), model_loader=loader,
                                 discovery_settings=disc, signal_settings=settings()) == 0
    assert [r[1:4] for r in events()] == [("accepted", "single_source", "marketing_campaign")]
    assert q("SELECT value->>'accepted' FROM pipeline_state WHERE key = 'signals_last_cycle'") == [("1",)]


def test_signals_job_runner():
    from app.workers.article_processor import _signals_job

    brand("Zentrova")
    process(("Zentrova ropes in actor Mira Kapoor as brand ambassador", None))
    result, code, _ = _signals_job(service(), {"reclassify": True})
    assert code is None and result["classified"] == 1


def test_admin_signals_views_and_audited_override(make_client):
    from tests.test_admin import make_admin

    brand("Zentrova")
    brand("Brixel Creative", industries=("technology_software",))
    process(("Zentrova ropes in actor Mira Kapoor as brand ambassador", None),
            ("Brixel Creative bags integrated marketing mandate for Zentrova", None))
    run()
    a = make_admin(make_client)
    summary = a.get("/admin/signals").json()
    assert summary["signals_by_type"]["marketing_campaign"]["responsible"] == 2
    assert summary["brand_roles"]["agency"] == 1 and summary["events"]["accepted/auto_policy"] == 1
    assert summary["pending_reasons"] == {"single_source_moderate_signal": 1}
    assert summary["policy"]["version"] == P.version and summary["last_cycle"]["accepted"] == 1
    page = a.get("/admin/signals/events?status=accepted").json()
    assert page["total"] == 1 and page["items"][0]["evidence_confidence"] == "high"
    assert a.get("/admin/signals/events?status=bogus").status_code == 422
    eid = page["items"][0]["id"]
    detail = a.get(f"/admin/signals/events/{eid}").json()
    assert detail["evidence"][0]["quote"].startswith("Zentrova ropes in") and detail["decisions"][0]["actor"] == "pipeline"
    assert a.get(f"/admin/signals/events/{uuid.uuid4()}").status_code == 404
    url = f"/admin/signals/events/{eid}/actions"
    assert a.post(url, json={"action": "reject"}).status_code == 403  # CSRF required
    assert a.post(url, json={"action": "delete"}, headers=csrf_headers(a)).status_code == 422
    r = a.post(url, json={"action": "reject", "notes": "duplicate"}, headers=csrf_headers(a))
    assert r.status_code == 200 and r.json()["status"] == "rejected" and r.json()["review_source"] == "manual"
    assert q("SELECT action FROM admin_audit_log WHERE action LIKE 'event.%'") == [("event.reject",)]
    run()
    assert q("SELECT status FROM events WHERE id = :e", e=eid) == [("rejected",)]
    job = a.post("/admin/jobs", json={"kind": "event_signals", "reclassify": True}, headers=csrf_headers(a))
    assert job.status_code == 202 and job.json()["params"] == {"reclassify": True}
    assert a.post("/admin/jobs", json={"kind": "crawl", "reclassify": True}, headers=csrf_headers(a)).status_code == 422
