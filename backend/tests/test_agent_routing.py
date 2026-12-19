"""Phase 15E: task-specific success criteria for agent findings and routing of useful findings into the automatic
pipeline (mentions -> relink / brand discovery -> signals -> eligibility), plus the NER commercial-possessive cue."""

from __future__ import annotations

import uuid
from datetime import timedelta

import pytest
from sqlalchemy import text

from app.agents.routing import TaskSpec, locate
from app.agents.schemas import CandidateSubmission
from app.agents.tools import ToolFailure
from app.agents.validation import submit_candidate
from app.db import get_sessionmaker
from tests.agent_helpers import NOW, candidate_args, make_agent, tool_context
from tests.digest_helpers import q
from tests.matching_helpers import add_event, article, source
from tests.processing_helpers import add_brand, make_extractor, make_processor

TITLE = "Zentrova ropes in actor Mira Kapoor as brand ambassador"
OTHER = "Zentrova ad film with Mira Kapoor launches nationwide"


def world():
    brand = add_brand("Zentrova")
    own = source("SYNTHETIC publisher one")
    a1 = article(TITLE, "Zentrova announced the signing on Monday.", NOW - timedelta(days=1), src=own,
                 url="https://pubone.example.com/zentrova-ambassador")
    with get_sessionmaker()() as s, s.begin():  # a1 is linked and is the event's evidence
        ent = s.execute(text("""INSERT INTO article_entities (id, article_id, name, normalized_name, entity_type,
                                source_field, start_offset, end_offset, extraction_method, resolution, brand_id)
                                VALUES (gen_random_uuid(), :a, 'Zentrova', 'zentrova', 'organization', 'title', 0, 8,
                                        'spacy_ner', 'linked', :b) RETURNING id"""), {"a": a1, "b": brand}).scalar()
        s.execute(text("""INSERT INTO article_brands (id, article_id, brand_id, link_method, evidence_entity_id)
                          VALUES (gen_random_uuid(), :a, :b, 'exact_name', :e)"""), {"a": a1, "b": brand, "e": ent})
    event = add_event(brand, "Zentrova brand ambassador", signal="brand_ambassador", articles=[a1], status="candidate")
    same_pub = article("Zentrova ambassador signing: what it means", "Zentrova and Mira Kapoor explained.",
                       NOW - timedelta(hours=20), src=own, url="https://pubone.example.com/zentrova-explainer")
    other = article(OTHER, "The Zentrova film features Mira Kapoor.", NOW - timedelta(hours=10),
                    src=source("SYNTHETIC publisher two"), url="https://pubtwo.example.org/zentrova-film")
    return {"brand": brand, "event": event, "a1": a1, "same_pub": same_pub, "other": other}


def ctx_for(spec, *article_ids, brand_ids=()):
    ctx = tool_context()
    ctx.task_spec = spec
    ctx.ledger.seen_brand_ids.update(brand_ids)
    with get_sessionmaker()() as s:
        for aid in article_ids:
            a = s.execute(text("SELECT id, title, summary, url, normalized_url, source_id, published_at "
                               "FROM articles WHERE id = :a"), {"a": aid}).first()
            ctx.ledger.add("A", str(a.id), kind="stored_article", url=a.url, normalized_url=a.normalized_url,
                           title=a.title, text=f"{a.title}\n{a.summary}", retrieved_at=NOW, tool_sequence=1,
                           published_at=a.published_at, article_id=a.id, source_id=a.source_id)
    return ctx


def submit(ctx, brand_id=None, *, ref, excerpt, **over):
    fields = {"signal_type": "marketing_campaign", "relevant_creator_categories": ["lifestyle"],
              "observed_fact": "Zentrova signed actor Mira Kapoor as its brand ambassador.",
              "title": "Zentrova signs Mira Kapoor"} | over
    args = candidate_args(brand_id, ref=ref, excerpt=excerpt, **fields)
    return submit_candidate(ctx, CandidateSubmission(**args))


def test_corroboration_refuses_the_events_own_source_and_same_publisher():
    w = world()
    spec = TaskSpec("corroboration", event_id=w["event"], brand_id=w["brand"])
    ctx = ctx_for(spec, w["a1"], w["same_pub"], brand_ids=[w["brand"]])
    with pytest.raises(ToolFailure, match="no independent evidence"):
        submit(ctx, w["brand"], ref="A1", excerpt="Zentrova ropes in actor Mira Kapoor")
    with pytest.raises(ToolFailure, match="no independent evidence"):
        submit(ctx, w["brand"], ref="A2", excerpt="Zentrova and Mira Kapoor explained")
    assert q("SELECT count(*) FROM discovery_candidates")[0][0] == 0  # submissions refused, nothing stored


def test_independent_corroboration_is_routed_into_the_pipeline():
    w = world()
    spec = TaskSpec("corroboration", event_id=w["event"], brand_id=w["brand"])
    ctx = ctx_for(spec, w["other"], brand_ids=[w["brand"]])
    out = submit(ctx, w["brand"], ref="A1", excerpt="The Zentrova film features Mira Kapoor")
    assert out.result["status"] == "routed"
    assert q("SELECT name, source_field, start_offset, extraction_method, resolution FROM article_entities "
             "WHERE article_id = :a", a=w["other"]) == [("Zentrova", "title", 0, "agent_evidence", "unresolved")]
    notes = q("SELECT validation_notes FROM discovery_candidates")[0][0]
    assert "useful: independent evidence from pubtwo.example.org" in notes and "mentions_added=1" in notes
    # the automatic pipeline takes it from here: relink links the mention, signals classify the new pair
    from app.processing.linking import relink
    from app.signals.config import SignalSettings
    from app.signals.service import SignalService
    import os

    assert relink(get_sessionmaker(), max_articles=10).links_added == 1
    assert q("SELECT count(*) FROM article_brands WHERE article_id = :a", a=w["other"])[0][0] == 1
    SignalService(get_sessionmaker(), SignalSettings(database_url=os.environ["DATABASE_URL"],
                                                     signals_llm_provider="off"), llm=False).run_cycle(now=NOW)
    assert q("SELECT count(*) FROM article_signals WHERE article_id = :a", a=w["other"])[0][0] == 1


def test_corroboration_refuses_coverage_far_from_the_event():
    w = world()
    old = article("Zentrova film with Mira Kapoor from last year", "Zentrova and Mira Kapoor, an old film.",
                  NOW - timedelta(days=200), src=source("SYNTHETIC publisher four"),
                  url="https://pubfour.example.org/zentrova-old")
    spec = TaskSpec("corroboration", event_id=w["event"], brand_id=w["brand"], window_days=45)
    ctx = ctx_for(spec, old, brand_ids=[w["brand"]])
    with pytest.raises(ToolFailure, match="more than 45 days"):
        submit(ctx, w["brand"], ref="A1", excerpt="Zentrova and Mira Kapoor, an old film")
    assert "within 45 days" in spec.requirement()


def test_discovery_refuses_already_linked_articles_and_routes_new_ones():
    w = world()
    ctx = ctx_for(TaskSpec("discovery"), w["a1"], w["other"], brand_ids=[w["brand"]])
    with pytest.raises(ToolFailure, match="already known"):
        submit(ctx, w["brand"], ref="A1", excerpt="Zentrova ropes in actor Mira Kapoor")
    assert submit(ctx, w["brand"], ref="A2", excerpt="Zentrova ad film with Mira Kapoor").result["status"] == "routed"


def test_unregistered_brand_goes_to_brand_discovery_policy_not_registry():
    src = source("SYNTHETIC publisher three")
    aid = article("Sharvari adds glamour to Lifestyle’s latest sale campaign",
                  "The film showcases Lifestyle’s winterwear collections.", NOW - timedelta(hours=5), src=src,
                  url="https://pubthree.example.net/lifestyle-sale")
    ctx = ctx_for(TaskSpec("discovery"), aid)
    out = submit(ctx, None, ref="A1", excerpt="Lifestyle’s latest sale campaign", proposed_brand_name="Lifestyle",
                 observed_fact="Lifestyle launched a sale campaign featuring Sharvari.", signal_type="marketing_campaign")
    assert out.result["status"] == "routed"
    from tests.test_brand_discovery import service

    service().ingest_mentions()  # 15A intake now reads agent mentions; its policy decides registration
    assert q("SELECT c.normalized_name FROM brand_candidate_mentions m JOIN brand_candidates c ON c.id = m.candidate_id"
             ) == [("lifestyle",)]
    assert q("SELECT count(*) FROM brands WHERE name = 'Lifestyle'")[0][0] == 0  # nothing registered by the agent


def test_without_a_task_the_legacy_review_queue_is_unchanged():
    w = world()
    ctx = ctx_for(None, w["a1"], brand_ids=[w["brand"]])
    assert submit(ctx, w["brand"], ref="A1", excerpt="Zentrova ropes in actor Mira Kapoor"
                  ).result["status"] == "pending_review"
    assert q("SELECT count(*) FROM article_entities WHERE extraction_method = 'agent_evidence'")[0][0] == 0


def test_agent_mentions_and_their_links_survive_reprocessing():
    w = world()
    ctx = ctx_for(TaskSpec("corroboration", event_id=w["event"], brand_id=w["brand"]), w["other"],
                  brand_ids=[w["brand"]])
    submit(ctx, w["brand"], ref="A1", excerpt="The Zentrova film features Mira Kapoor")
    from app.processing.linking import relink

    relink(get_sessionmaker(), max_articles=10)
    with get_sessionmaker()() as s, s.begin():
        s.execute(text("UPDATE articles SET processing_status = 'pending', processing_attempts = 0 WHERE id = :a"),
                  {"a": w["other"]})
    make_processor(extractor=make_extractor({"ORG": []})).run_cycle()  # NER finds nothing this time
    assert ("agent_evidence", "linked") in q(
        "SELECT extraction_method, resolution FROM article_entities WHERE article_id = :a", a=w["other"])
    assert q("SELECT count(*) FROM article_brands WHERE article_id = :a", a=w["other"])[0][0] == 1


def test_locate_is_word_bounded_and_prefers_exact_case():
    assert locate(["Lifestyle"], [("title", "lifestyle tips"), ("summary", "Lifestyle’s sale")]) == (
        "summary", 0, 9, "Lifestyle")
    assert locate(["Ola"], [("title", "Olaf goes shopping")]) is None


def test_commercial_possessive_cue_recovers_mislabelled_brands_only_in_commercial_context():
    from app.processing.entities import BrandLexicon

    x = make_extractor({"PERSON": ["Lifestyle", "Sharvari"], "GPE": ["Mumbai"]})
    lex = BrandLexicon([])
    found = x.extract("Sharvari adds glamour to Lifestyle’s latest sale campaign",
                      "Sharvari’s new film releases Friday. Mumbai’s new stores open.", lex)
    assert [(e.name, e.entity_type, e.spacy_label) for e in found] == [("Lifestyle", "organization", "PERSON")]
    from app.brand_discovery.rules import MentionEvidence, mention_signals

    title = "Sharvari adds glamour to Lifestyle’s latest sale campaign"
    start = title.index("Lifestyle")
    sig = mention_signals(MentionEvidence(entity_id="e", article_id="a", source_id=None, name="Lifestyle",
                                          source_field="title", start=start, end=start + 9, text=title))
    assert "possessive_commercial" in sig.kinds and sig.marketing


def test_research_tasks_hide_tools_they_cannot_use():
    from app.agents.llm.mock import call

    agent, _ = make_agent([call("fetch_rss", source_id=str(uuid.uuid4())), call("finish", outcome="no_finding",
                                                                                summary="nothing")])
    agent.task_spec = TaskSpec("corroboration", event_id=uuid.uuid4())
    report = agent.run()
    names = [t.name for t in agent.specs]
    assert "fetch_rss" not in names and "get_creator_demand" not in names and "search_web" in names
    assert report.steps[0].status == "rejected" and report.steps[0].summary == "unknown tool"
    assert "Registered active sources" not in agent.messages[0].message.content
    assert "INDEPENDENT EVIDENCE" in agent.messages[0].message.content


def test_routed_second_publisher_corroborates_event_to_acceptance_and_leads():
    """A moderate single-source event waits for corroboration; an agent-found page from another publisher, routed
    through the normal pipeline, lets the eligibility policy accept it and matching create a lead. No review step."""
    from tests.matching_helpers import add_creator, leads_of, matcher, seed_niches
    from tests.processing_helpers import BASE_TIME, add_article, fixture_source
    from tests.test_signals import brand, events, run

    seed_niches()
    zid = brand("Zentrova")
    beauty = add_creator("beauty@example.com", ["beauty"], keywords=["serum"])
    first = add_article(fixture_source(), "How Zentrova built its creator playbook",  # commentary: moderate only
                        "Zentrova launched an influencer campaign with creators for its new serum.")
    make_processor(extractor=make_extractor({"ORG": [], "PRODUCT": []})).run_cycle()
    run()
    assert q("SELECT status, decision_reasons->>0 FROM events") == [("candidate", "single_source_moderate_signal")]
    assert leads_of(beauty) == []
    other_src = source("SYNTHETIC publisher two")
    second = add_article(other_src, "Inside Zentrova's creator playbook for its serum",
                         "Zentrova launched an influencer campaign with beauty creators, the company said.", hours=2)
    with get_sessionmaker()() as s, s.begin():  # the page the agent fetched lives on another publisher's domain
        s.execute(text("UPDATE articles SET url = :u, normalized_url = :u WHERE id = :a"),
                  {"u": "https://pubtwo.example.org/zentrova-serum", "a": second})
    event = q("SELECT id FROM events")[0][0]
    ctx = ctx_for(TaskSpec("corroboration", event_id=event, brand_id=zid), second, brand_ids=[zid])
    assert submit(ctx, zid, ref="A1", excerpt="Zentrova launched an influencer campaign with beauty creators",
                  signal_type="influencer_campaign").result["status"] == "routed"
    make_processor(extractor=make_extractor({"ORG": [], "PRODUCT": []})).run_cycle()
    run()
    after = events()
    assert [(n, st) for n, st, *_ in after] == [("Zentrova", "accepted")] and after[0][-1][0] == "corroborated"
    assert first in [r[0] for r in q("SELECT article_id FROM event_articles")]
    matcher().run(now=BASE_TIME + timedelta(days=3))
    assert len(leads_of(beauty)) == 1


def _finished_task(run_id, event_id):
    with get_sessionmaker()() as s, s.begin():
        return s.execute(text("""INSERT INTO research_tasks (id, kind, status, dedup_key, event_id, agent_run_id,
                                 finished_at, result) VALUES (gen_random_uuid(), 'event_investigation', 'no_finding',
                                 :k, :e, :r, now(), '{"agent": {"corroboration": "pending"}}') RETURNING id"""),
                         {"k": f"t:{uuid.uuid4()}", "e": event_id, "r": run_id}).scalar()


def _join(event_id, article_id, brand_id):
    with get_sessionmaker()() as s, s.begin():
        s.execute(text("INSERT INTO event_articles (event_id, article_id, brand_id, is_representative) "
                       "VALUES (:e, :a, :b, false)"), {"e": event_id, "a": article_id, "b": brand_id})


def _routed(w, article_id):
    ctx = ctx_for(TaskSpec("corroboration", event_id=w["event"], brand_id=w["brand"]), article_id,
                  brand_ids=[w["brand"]])
    out = submit(ctx, w["brand"], ref="A1", excerpt=q("SELECT title FROM articles WHERE id = :a", a=article_id)[0][0])
    assert out.result["status"] == "routed"
    assert q("SELECT event_id FROM discovery_candidates WHERE id = :c", c=out.result["candidate_id"]) == [(w["event"],)]
    return out.result["candidate_id"], _finished_task(ctx.run_id, w["event"])


def test_corroboration_is_confirmed_only_when_grouping_adds_an_independent_story_to_the_event():
    from app.agents.routing import confirm_corroborations

    w = world()
    cand, task = _routed(w, w["other"])
    assert confirm_corroborations(get_sessionmaker(), NOW) == {"corroborated": 0, "not_corroborated": 0}  # waiting
    _join(w["event"], w["other"], w["brand"])
    assert confirm_corroborations(get_sessionmaker(), NOW)["corroborated"] == 1
    assert q("SELECT status FROM discovery_candidates WHERE id = :c", c=cand) == [("corroborated",)]
    assert q("SELECT status, result->'agent'->>'corroboration' FROM research_tasks WHERE id = :t", t=task) == [
        ("succeeded", "corroborated")]


def test_coverage_grouped_elsewhere_or_copied_or_never_grouped_is_not_corroboration():
    from app.agents.routing import confirm_corroborations

    w = world()  # 1) grouping put the cited article into a different event of the brand
    cand, task = _routed(w, w["other"])
    elsewhere = add_event(w["brand"], "Zentrova ad film", signal="marketing_campaign", articles=[w["other"]],
                          status="candidate")
    assert elsewhere
    assert confirm_corroborations(get_sessionmaker(), NOW)["not_corroborated"] == 1
    assert q("SELECT status, validation_notes LIKE '%different event%' FROM discovery_candidates WHERE id = :c",
             c=cand) == [("not_corroborated", True)]
    assert q("SELECT status FROM research_tasks WHERE id = :t", t=task) == [("no_finding",)]


def test_a_copy_of_the_events_story_does_not_corroborate_and_waiting_is_bounded():
    from app.agents.routing import CORROBORATION_WAIT, confirm_corroborations

    w = world()
    copy = article(TITLE, "Zentrova announced the signing on Monday.", NOW - timedelta(hours=2),
                   src=source("SYNTHETIC syndicator"), url="https://pubfive.example.net/zentrova-ambassador")
    with get_sessionmaker()() as s, s.begin():  # same content hash as the event's article: a syndicated copy
        s.execute(text("UPDATE articles SET content_hash = (SELECT content_hash FROM articles WHERE id = :o) "
                       "WHERE id = :c"), {"o": w["a1"], "c": copy})
    cand, _ = _routed(w, copy)
    _join(w["event"], copy, w["brand"])
    assert confirm_corroborations(get_sessionmaker(), NOW)["not_corroborated"] == 1
    assert "copy of an existing story" in q("SELECT validation_notes FROM discovery_candidates WHERE id = :c",
                                            c=cand)[0][0]
    w2_cand, _ = _routed(w, w["other"])  # never grouped: settled after the wait, not before
    assert confirm_corroborations(get_sessionmaker(), NOW)["not_corroborated"] == 0
    from datetime import UTC, datetime

    later = datetime.now(UTC) + CORROBORATION_WAIT + timedelta(hours=1)
    assert confirm_corroborations(get_sessionmaker(), later)["not_corroborated"] == 1
