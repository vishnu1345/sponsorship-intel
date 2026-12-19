"""MS1: unified evidence, signal taxonomy, identity resolution, corroboration, relationships, adapter framework.
SYNTHETIC fixtures only (tests/evidence_fixtures.py); no network."""

from __future__ import annotations

import threading
import uuid
from datetime import timedelta

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from app.db import get_sessionmaker
from app.evidence import adapters  # noqa: F401  (registers news_rss)
from app.evidence import corroboration as corr
from app.evidence.adapters import registry
from app.evidence.adapters.base import (
    AccessDenied,
    AdapterSpec,
    Capabilities,
    DiscoveredItem,
    Quota,
    RateLimit,
    RawDocument,
    RetryPolicy,
    SafeFetchGateway,
    SignalCandidate,
    SourceAdapter,
)
from app.evidence.adapters.runner import AdapterRunner, adapter_overview, set_enabled
from app.evidence.config import EvidenceSettings
from app.evidence.relationships import get_or_create_creator, normalize_handle, record_relationship
from app.evidence.resolution import resolve_brand
from app.evidence.service import (
    EvidenceDraft,
    EvidenceLink,
    SignalDraft,
    confirm_signal,
    freshness_band,
    ingest_evidence,
    record_signal,
    refresh_lifecycles,
    recompute_signal,
    reresolve_open_signals,
)
from app.evidence.taxonomy import LEGACY_TYPE_MAP, SIGNAL_TAXONOMY, SIGNAL_TYPES, class_of
from app.models import SponsorshipSignal
from tests.digest_helpers import q
from tests.evidence_fixtures import NOW, RECRUIT_QUOTE, T0, draft, fixture
from tests.processing_helpers import add_brand

SET = EvidenceSettings(database_url="x", evidence_adapters_enabled=True)


def S():
    return get_sessionmaker()()


def ingest(d, **kw):
    with S() as s, s.begin():
        r = ingest_evidence(s, d, settings=SET, now=NOW, **kw)
        s.expunge_all()
        return r


def signal(d: SignalDraft):
    with S() as s, s.begin():
        sig = record_signal(s, d, settings=SET, now=NOW)
        s.expunge_all()
        return sig


def brand(name="Zentrova", *, state="curated", country=None, domain=None, aliases=()):
    bid = add_brand(name, aliases, domain=domain)
    q_ = "UPDATE brands SET verification_state = :v, country_code = :c WHERE id = :i"
    with S() as s, s.begin():
        s.execute(text(q_), {"v": state, "c": country, "i": bid})
    return bid


def sig_draft(ev_id, signal_type="direct_creator_recruitment", name="Zentrova", quote=RECRUIT_QUOTE, **kw):
    return SignalDraft(signal_type=signal_type, subject_name=name, is_synthetic=True,
                       evidence=[EvidenceLink(ev_id, "primary", quote)], **kw)


# --- taxonomy ---------------------------------------------------------------------------------------------------


def test_taxonomy_covers_required_types_and_separates_discovery_candidates():
    required = {"direct_creator_recruitment", "disclosed_sponsorship", "gifted_collaboration", "affiliate_partnership",
                "ambassador_program", "creator_led_advertising", "general_advertising_activity", "product_launch",
                "marketing_campaign", "influencer_marketing_hiring", "agency_recruitment", "seasonal_activity",
                "creator_reported_outcome"}
    assert required <= set(SIGNAL_TYPES)
    assert class_of("brand_discovery") == "brand_discovery_candidate"
    assert class_of("direct_creator_recruitment") == "sponsorship_signal"
    assert class_of("influencer_marketing_hiring") == "indirect_indicator"
    assert class_of("product_launch") == "context_activity"
    assert set(LEGACY_TYPE_MAP.values()) <= set(SIGNAL_TAXONOMY)
    assert "funding_announcement" not in LEGACY_TYPE_MAP and "brand_partnership" not in LEGACY_TYPE_MAP


# --- evidence ingestion -----------------------------------------------------------------------------------------


def test_ingest_each_source_type_with_provenance_and_unknown_dates():
    ids = {}
    for name in ("recruitment_page", "video_description", "ad_library", "affiliate_page", "job_posting", "creator_report", "news"):
        r = ingest(fixture(name))
        assert r.outcome == "created"
        ids[name] = r.evidence.id
    assert q("SELECT count(*) FROM evidence_records")[0][0] == 7
    r = ingest(fixture("news", canonical_url="https://synthetic-wire.example.com/undated", published=None,
                       text="SYNTHETIC FIXTURE. Undated Zentrova piece about something else entirely."))
    row = q("SELECT published_at, observed_at, provenance->>'fixture', publisher_key FROM evidence_records WHERE id = :i", i=r.evidence.id)[0]
    assert row[0] is None and row[1] == T0 and row[2] == "SYNTHETIC" and row[3] == "synthetic-wire.example.com"


def test_reobservation_is_idempotent_and_revision_is_tracked():
    first = ingest(fixture("recruitment_page"))
    again = ingest(fixture("recruitment_page", observed=T0 + timedelta(days=1)))
    assert again.outcome == "observed_again" and again.evidence.id == first.evidence.id
    assert q("SELECT count(*), max(observation_count), max(last_observed_at) FROM evidence_records")[0] == (1, 2, T0 + timedelta(days=1))
    changed = ingest(fixture("recruitment_page", observed=T0 + timedelta(days=2), text="SYNTHETIC FIXTURE. The page now says something new."))
    assert changed.outcome == "revised"
    row = q("SELECT revision, observation_count, jsonb_array_length(provenance->'fingerprint_history') FROM evidence_records")[0]
    assert row == (2, 3, 1)


def test_late_date_fills_unknown_but_never_replaces_known():
    r = ingest(fixture("news", published=None))
    ingest(fixture("news", published=T0 - timedelta(days=1)))
    ingest(fixture("news", published=T0 + timedelta(days=5)))
    assert q("SELECT published_at FROM evidence_records WHERE id = :i", i=r.evidence.id)[0][0] == T0 - timedelta(days=1)


def test_personal_data_is_scrubbed_and_unsafe_input_rejected():
    r = ingest(fixture("recruitment_page"))
    t = q("SELECT observed_text FROM evidence_records WHERE id = :i", i=r.evidence.id)[0][0]
    assert "hello@" not in t and "98765" not in t and "[email]" in t and "[phone]" in t
    with pytest.raises(ValueError):
        ingest(draft("brand_website", "http://127.0.0.1/admin", "SYNTHETIC FIXTURE x"))
    with pytest.raises(ValueError):
        ingest(EvidenceDraft(source_type="brand_website", adapter_key="t", observed_text="x"))  # no identity
    with pytest.raises(ValueError):
        ingest(draft("not_a_type", "https://a.example.com/x", "SYNTHETIC FIXTURE x"))


def test_real_and_synthetic_identity_cannot_collide():
    ingest(fixture("news"))
    with pytest.raises(ValueError):
        ingest(fixture("news", synthetic=False))


# --- identity resolution ----------------------------------------------------------------------------------------


def test_resolution_is_conservative():
    z = brand("Zentrova", domain="zentrova.example.com", country="IN")
    with S() as s:
        r = resolve_brand(s, "Zentrova", domain="https://www.zentrova.example.com/x")
        assert (r.status, r.brand_id) == ("resolved", z) and "domain_match" in r.basis
        assert resolve_brand(s, "Zentrova").status == "resolved"  # curated brand, name only
        # same name, a DIFFERENT company website: never attached automatically
        other = resolve_brand(s, "Zentrova", domain="zentrova-shop.example.net")
        assert other.status == "ambiguous" and other.basis == ("same_name_different_domain",) and other.brand_id is None
        assert resolve_brand(s, "Zentrova", country="US").status == "ambiguous"
        assert resolve_brand(s, "Quillstone Labs").status == "unresolved"
        assert resolve_brand(s, "ab").status == "unresolved"


def test_provisional_brand_needs_corroboration_and_duplicate_names_are_ambiguous():
    brand("Brixel", state="provisional", country="IN")
    with S() as s:
        assert resolve_brand(s, "Brixel").status == "ambiguous"
        assert resolve_brand(s, "Brixel", country="IN").status == "resolved"
    brand("Vantora")
    add_brand("Vantora", domain="vantora.example.org")
    with S() as s:
        r = resolve_brand(s, "Vantora")
        assert r.status == "ambiguous" and len(r.candidate_brand_ids) == 2


def test_signal_with_unresolved_or_ambiguous_identity_stays_a_candidate():
    ev = ingest(fixture("recruitment_page")).evidence.id
    sig = signal(sig_draft(ev, name="Quillstone Labs"))
    assert (sig.identity_status, sig.brand_id, sig.evidence_quality) == ("unresolved", None, "weak")
    brand("Zentrova", domain="zentrova.example.com")
    ev2 = ingest(fixture("affiliate_page")).evidence.id
    amb = signal(sig_draft(ev2, "affiliate_partnership", "Zentrova", quote=None, subject_domain="zentrova-shop.example.net"))
    assert amb.identity_status == "ambiguous" and amb.brand_id is None and len(amb.candidate_brand_ids) == 1
    assert q("SELECT count(*) FROM sponsorship_signals WHERE brand_id IS NOT NULL")[0][0] == 0
    with pytest.raises(IntegrityError), S() as s, s.begin():
        s.execute(text("UPDATE sponsorship_signals SET brand_id = :b WHERE id = :i"),
                  {"b": add_brand("Other"), "i": sig.id})  # brand without 'resolved' status violates the CHECK


def test_open_signals_resolve_later_and_merge_into_existing_resolved_signal():
    ev = ingest(fixture("recruitment_page")).evidence.id
    sig = signal(sig_draft(ev, name="Zentrova"))
    assert sig.identity_status == "unresolved"
    bid = brand("Zentrova")
    with S() as s, s.begin():
        assert reresolve_open_signals(s, settings=SET) == {"checked": 1, "resolved": 1, "merged": 0}
    assert q("SELECT identity_status, brand_id FROM sponsorship_signals") == [("resolved", bid)]


def test_resolving_an_open_signal_merges_it_into_the_existing_resolved_one():
    ev1 = ingest(fixture("recruitment_page")).evidence.id
    open_sig = signal(sig_draft(ev1, name="Zentrova"))
    brand("Zentrova")
    ev2 = ingest(fixture("affiliate_page")).evidence.id
    resolved = signal(sig_draft(ev2, name="Zentrova", quote=None))
    assert open_sig.id != resolved.id and resolved.identity_status == "resolved"
    with S() as s, s.begin():
        assert reresolve_open_signals(s, settings=SET)["merged"] == 1
    assert q("SELECT lifecycle FROM sponsorship_signals WHERE id = :i", i=open_sig.id)[0][0] == "superseded"
    assert q("SELECT count(*) FROM signal_evidence WHERE signal_id = :i", i=resolved.id)[0][0] == 2


# --- signals: compensation, requirements, dedup -----------------------------------------------------------------


def test_paid_is_never_inferred_from_weak_or_unsupported_evidence():
    brand("Zentrova")
    ev = ingest(fixture("video_description")).evidence.id
    # no explicit basis -> downgraded
    s1 = signal(sig_draft(ev, "disclosed_sponsorship", quote="Paid partnership with Zentrova", compensation_type="paid"))
    assert s1.compensation_type == "unknown" and "paid_not_supported_downgraded" in s1.reasons
    # explicit basis + verbatim quote but only weak evidence (single undated secondary item) -> still downgraded
    ev_weak = ingest(fixture("news", canonical_url="https://synthetic-wire.example.com/p", published=None,
                             text="SYNTHETIC FIXTURE. Zentrova said to pay creators.")).evidence.id
    s2 = signal(sig_draft(ev_weak, "disclosed_sponsorship", quote="Zentrova said to pay creators", compensation_type="paid",
                          compensation_basis="explicit_statement", topic_key="weak"))
    assert s2.evidence_quality == "weak" and s2.compensation_type == "unknown"
    # explicit basis + quote + dated first-party evidence -> kept
    ev_ok = ingest(fixture("recruitment_page")).evidence.id
    s3 = signal(sig_draft(ev_ok, "direct_creator_recruitment", compensation_type="paid", compensation_basis="explicit_statement",
                          topic_key="ok"))
    assert s3.compensation_type == "paid" and s3.verification_status == "single_source"
    assert s3.creator_eligibility == "not_evaluated"
    with pytest.raises(IntegrityError), S() as s, s.begin():
        s.execute(text("UPDATE sponsorship_signals SET compensation_type = 'paid', compensation_basis = NULL WHERE id = :i"), {"i": s1.id})


def test_requirements_need_a_verbatim_quote_and_valid_shape():
    brand("Zentrova")
    ev = ingest(fixture("recruitment_page")).evidence.id
    ok = signal(sig_draft(ev, requirements={"min_followers": 10000, "platforms": ["instagram"], "bogus": 1},
                          requirements_quote="at least 10000 followers on Instagram"))
    assert ok.requirements == {"min_followers": 10000, "platforms": ["instagram"], "_quote": "at least 10000 followers on Instagram"}
    ev2 = ingest(fixture("affiliate_page")).evidence.id
    bad = signal(sig_draft(ev2, "affiliate_partnership", quote=None, requirements={"min_followers": 500},
                           requirements_quote="not in the text", topic_key="b"))
    assert bad.requirements == {} and "requirements_unsupported_dropped" in bad.reasons


def test_invalid_quotes_are_dropped_and_signals_deduplicate_across_sources():
    brand("Zentrova")
    ev = ingest(fixture("recruitment_page")).evidence.id
    ev_b = ingest(fixture("affiliate_page")).evidence.id
    a = signal(sig_draft(ev, quote="invented quote that is not in the text"))
    assert "quote_not_verbatim_dropped" in a.reasons
    assert q("SELECT quote FROM signal_evidence")[0][0] is None
    b = signal(sig_draft(ev_b, quote=None))  # same brand/type/topic from another source: same signal
    assert b.id == a.id and q("SELECT count(*) FROM sponsorship_signals")[0][0] == 1
    assert q("SELECT count(*) FROM signal_evidence")[0][0] == 2
    signal(sig_draft(ev_b, quote=None))  # idempotent
    assert q("SELECT count(*) FROM signal_evidence")[0][0] == 2


# --- corroboration ----------------------------------------------------------------------------------------------


def corroboration_of(sig_id):
    with S() as s:
        pairs = corr.counting_evidence(s, sig_id)
        return len(corr.independent_groups([e for e, _ in pairs]))


def test_syndicated_copies_repeats_and_same_publisher_are_not_independent():
    brand("Zentrova")
    base = ("SYNTHETIC FIXTURE. Zentrova will invite fifty beauty creators to review its new serum in January, the company said. "
            "The programme, open to creators in India with an engaged audience on Instagram and YouTube, will run for six weeks and include "
            "product shipments, a brief on ingredients and a call with the brand team. Applications close at the end of the month and shortlisted "
            "creators will be contacted by the marketing team before the launch event in Mumbai.")
    a = ingest(draft("news_article", "https://wire-a.example.com/1", base, title="Zentrova invites creators")).evidence
    copy = ingest(draft("news_article", "https://wire-b.example.com/copy", base, title="Zentrova invites creators")).evidence
    near = ingest(draft("news_article", "https://wire-c.example.com/near", base.replace("fifty", "50"),
                        title="Zentrova invites creators")).evidence
    assert copy.origin_evidence_id == a.id and near.origin_evidence_id == a.id
    same_pub = ingest(draft("news_article", "https://wire-a.example.com/2", "SYNTHETIC FIXTURE. A second wire-a page about a different matter.",
                            title="Other")).evidence
    sig = signal(SignalDraft("direct_creator_recruitment", "Zentrova", is_synthetic=True, evidence=[
        EvidenceLink(x.id, "supporting", None) for x in (a, copy, near, same_pub)]))
    assert corroboration_of(sig.id) == 1 and sig.verification_status == "single_source"
    again = ingest(draft("news_article", "https://wire-a.example.com/1", base, title="Zentrova invites creators"))
    assert again.outcome == "observed_again"
    assert corroboration_of(sig.id) == 1


def test_independent_sources_corroborate_and_contradiction_or_rejection_changes_status():
    brand("Zentrova")
    a = ingest(fixture("recruitment_page")).evidence
    b = ingest(fixture("news")).evidence
    c = ingest(fixture("creator_report")).evidence
    sig = signal(SignalDraft("direct_creator_recruitment", "Zentrova", is_synthetic=True,
                             evidence=[EvidenceLink(a.id, "primary", RECRUIT_QUOTE), EvidenceLink(b.id, "supporting", None)]))
    assert sig.verification_status == "corroborated" and sig.evidence_quality == "strong"
    with S() as s, s.begin():
        s.execute(text("UPDATE evidence_records SET verification_status = 'rejected' WHERE id = :i"), {"i": b.id})
        recompute_signal(s, s.get(SponsorshipSignal, sig.id), settings=SET)
    assert q("SELECT verification_status FROM sponsorship_signals")[0][0] == "single_source"
    signal(SignalDraft("direct_creator_recruitment", "Zentrova", is_synthetic=True, evidence=[EvidenceLink(c.id, "contradicting", None)]))
    assert q("SELECT verification_status FROM sponsorship_signals")[0][0] == "disputed"


def test_confirmation_requires_verified_strong_evidence():
    brand("Zentrova")
    ev = ingest(fixture("recruitment_page")).evidence
    sig = signal(sig_draft(ev.id))
    with S() as s, s.begin(), pytest.raises(ValueError):
        confirm_signal(s, sig.id, "reviewer")
    with S() as s, s.begin():
        s.execute(text("UPDATE evidence_records SET verification_status = 'verified' WHERE id = :i"), {"i": ev.id})
        assert confirm_signal(s, sig.id, "reviewer").verification_status == "confirmed"
    with pytest.raises(IntegrityError), S() as s, s.begin():
        s.execute(text("UPDATE sponsorship_signals SET identity_status = 'ambiguous', brand_id = NULL"))  # confirmed needs resolved


def test_freshness_distinguishes_unknown_dates_from_observed_dates():
    brand("Zentrova")
    dated = ingest(fixture("recruitment_page")).evidence
    undated = ingest(fixture("news", published=None)).evidence
    s1 = signal(sig_draft(dated.id))
    s2 = signal(SignalDraft("product_launch", "Zentrova", is_synthetic=True, evidence=[EvidenceLink(undated.id, "primary", None)]))
    assert (s1.freshness_basis, s2.freshness_basis) == ("published", "observed_only")
    assert freshness_band(s1, SET, NOW) == "fresh" and freshness_band(s2, SET, NOW) == "fresh_observed_only"
    assert freshness_band(s1, SET, NOW + timedelta(days=100)) == "stale"


def test_expiry():
    brand("Zentrova")
    ev = ingest(fixture("recruitment_page")).evidence
    signal(sig_draft(ev.id, expires_at=T0 + timedelta(days=2)))  # already past at NOW: expired on creation
    assert q("SELECT lifecycle FROM sponsorship_signals")[0][0] == "expired"
    live = signal(sig_draft(ev.id, "affiliate_partnership", quote=None, expires_at=NOW + timedelta(days=2), topic_key="live"))
    assert live.lifecycle == "active"
    with S() as s, s.begin():
        assert refresh_lifecycles(s, now=NOW + timedelta(days=3)) == 1
    assert q("SELECT lifecycle FROM sponsorship_signals WHERE topic_key = 'live'")[0][0] == "expired"


# --- synthetic isolation ----------------------------------------------------------------------------------------


def test_synthetic_and_real_rows_cannot_be_linked_and_synthetic_is_never_eligible():
    brand("Zentrova")
    real = ingest(fixture("news", url="https://real.example.com/x", synthetic=False, canonical_url="https://real.example.com/x")).evidence
    syn = ingest(fixture("recruitment_page")).evidence
    with pytest.raises(ValueError):
        signal(sig_draft(real.id))
    s = signal(sig_draft(syn.id))
    with pytest.raises(IntegrityError), S() as sess, sess.begin():  # DB-level: wrong is_synthetic on the evidence side
        sess.execute(text("INSERT INTO signal_evidence (signal_id, evidence_id, is_synthetic, role) VALUES (:s, :e, true, 'supporting')"),
                     {"s": s.id, "e": real.id})
    with pytest.raises(IntegrityError), S() as sess, sess.begin():
        sess.execute(text("UPDATE sponsorship_signals SET creator_eligibility = 'eligible', eligibility_policy_version = 'x' WHERE id = :i"), {"i": s.id})


def test_new_tables_are_never_read_by_creator_facing_code():
    import pathlib
    root = pathlib.Path(__file__).resolve().parent.parent / "app"
    names = ("sponsorship_signals", "evidence_records", "SponsorshipSignal", "EvidenceRecord", "signal_evidence")
    for pkg in ("matching", "notifications", "routers", "pitches", "crm.py", "feedback.py", "profiles.py"):
        p = root / pkg
        files = [p] if p.is_file() else list(p.rglob("*.py"))
        for f in files:
            body = f.read_text()
            assert not any(n in body for n in names), f"{f} must not read MS1 tables until eligibility is validated"


# --- relationships ----------------------------------------------------------------------------------------------


def test_relationships_use_public_handles_only_and_need_resolved_brands():
    bid = brand("Zentrova")
    ev = ingest(fixture("creator_report")).evidence
    with S() as s, s.begin():
        c = get_or_create_creator(s, "instagram", "@Synthetic_Ava", is_synthetic=True)
        assert get_or_create_creator(s, "instagram", "synthetic_ava", is_synthetic=True).id == c.id
        r1 = record_relationship(s, brand_id=bid, creator=c, relationship_type="gifted", evidence_id=ev.id,
                                 compensation_type="paid")  # paid without a basis is downgraded
        r2 = record_relationship(s, brand_id=bid, creator=c, relationship_type="gifted", evidence_id=ev.id)
        assert r1.id == r2.id and r2.observation_count == 1 and r2.compensation_type == "unknown"
        with pytest.raises(ValueError):
            normalize_handle("not a handle!")
        with pytest.raises(ValueError):
            record_relationship(s, brand_id=uuid.uuid4(), creator=c, relationship_type="gifted", evidence_id=ev.id)
    fks = q("""SELECT DISTINCT c.relname, f.relname FROM pg_constraint k JOIN pg_class c ON c.oid = k.conrelid
               JOIN pg_class f ON f.oid = k.confrelid WHERE k.contype = 'f'
               AND c.relname IN ('observed_creators', 'creator_platform_identities', 'brand_creator_relationships', 'relationship_evidence')""")
    assert not any(t in ("users", "creator_profiles", "creator_brand_relationships", "creator_brand_notes") for _, t in fks)


# --- adapter framework ------------------------------------------------------------------------------------------


class FakeFetcher:
    def __init__(self, pages=None, fail=()):
        self.pages, self.fail, self.calls = pages or {}, set(fail), []

    def fetch(self, url, **kw):
        self.calls.append((url, kw))
        if url in self.fail:
            raise RuntimeError("boom")
        return type("R", (), {"content": self.pages.get(url, "").encode(), "http_status": 200})()


class FakeRobots:
    def __init__(self, deny=()):
        self.deny = set(deny)

    def allowed(self, url):
        return url not in self.deny


URLS = [f"https://zentrova.example.com/p{i}" for i in range(4)]


class SyntheticAdapter(SourceAdapter):
    spec = AdapterSpec(key="synthetic_test", display_name="SYNTHETIC test adapter", version="1",
                       capabilities=Capabilities(discover=True, fetch=True, source_types=("brand_website",)),
                       rate_limit=RateLimit(600, 0), quota=Quota(max_requests_per_day=10, max_items_per_run=3),
                       retry=RetryPolicy(max_attempts=2, run_failure_backoff_seconds=60))

    def discover(self, ctx):
        done = ctx.checkpoint.get("done", [])
        for u in URLS:
            if u not in done:
                yield DiscoveredItem(u)

    def fetch(self, ctx, item):
        resp = ctx.gateway.get(item.ref)
        return RawDocument(item.ref, resp.content.decode(), ctx.now())

    def normalize(self, raw):
        return draft("brand_website", raw.ref, raw.content, observed=raw.fetched_at)

    def extract(self, d):
        return [SignalCandidate("direct_creator_recruitment", "Zentrova", quote=RECRUIT_QUOTE),
                SignalCandidate("direct_creator_recruitment", "Zentrova", quote="not present in the page")]

    def advance_checkpoint(self, cp, item, d):
        return {"done": [*cp.get("done", []), item.ref]}


@pytest.fixture
def adapter():
    a = SyntheticAdapter()
    registry.unregister("synthetic_test")
    registry.register(a)
    yield a
    registry.unregister("synthetic_test")


def runner(fetcher=None, robots=None, settings=SET, clock=lambda: NOW):
    fetcher = fetcher or FakeFetcher({u: RECRUIT_QUOTE + f" page {u}" for u in URLS})
    return AdapterRunner(get_sessionmaker(), lambda spec, max_requests=None: SafeFetchGateway(
        fetcher, robots or FakeRobots(), spec, max_requests=max_requests, sleep=lambda s: None), settings=settings, now=clock), fetcher


def test_adapters_are_disabled_until_enabled(adapter):
    r, _ = runner()
    assert r.run("synthetic_test").reason == "disabled"
    assert runner(settings=EvidenceSettings(database_url="x"))[0].run("synthetic_test").reason == "master_switch_off"
    with S() as s, s.begin():
        set_enabled(s, "synthetic_test", True)
    off = EvidenceSettings(database_url="x", evidence_adapters_enabled=True, evidence_disabled_adapters="Synthetic_Test")
    assert runner(settings=off)[0].run("synthetic_test").reason == "disabled_by_config"
    with S() as s:
        assert {o["key"]: o["enabled"] for o in adapter_overview(s)}["news_rss"] is True
    assert runner()[0].run("news_rss").reason == "not_runnable"  # the news adapter has no discovery of its own


def test_run_persists_evidence_signals_checkpoint_metrics_and_validates_quotes(adapter):
    brand("Zentrova")
    with S() as s, s.begin():
        set_enabled(s, "synthetic_test", True)
    r, fetcher = runner()
    rep = r.run("synthetic_test")
    assert rep.status == "success" and rep.metrics["discovered"] == 3  # max_items_per_run
    assert rep.metrics["evidence_created"] == 3 and rep.metrics["signals_recorded"] == 3
    assert rep.metrics["candidates_rejected"] == 3  # the invented quote is rejected by validation
    assert all(kw["max_retries"] == 1 for _, kw in fetcher.calls)  # retry policy reaches the fetcher
    st = q("SELECT checkpoint->'done', quota_used, lease_until, last_status FROM adapter_state")[0]
    assert len(st[0]) == 3 and st[1] == 3 and st[2] is None and st[3] == "success"
    assert q("SELECT status, metrics->>'requests' FROM adapter_runs") == [("success", "3")]
    assert q("SELECT count(*) FROM sponsorship_signals WHERE is_synthetic")[0][0] == 1  # one brand/type/topic signal, 3 pieces of evidence
    assert q("SELECT count(*) FROM signal_evidence")[0][0] == 3
    # next run resumes from the checkpoint and is idempotent
    rep2 = r.run("synthetic_test")
    assert rep2.metrics["discovered"] == 1 and rep2.metrics["evidence_created"] == 1
    assert r.run("synthetic_test").metrics["discovered"] == 0


def test_item_failures_are_isolated_robots_respected_and_failed_runs_back_off(adapter):
    with S() as s, s.begin():
        set_enabled(s, "synthetic_test", True)
    r, _ = runner(fetcher=FakeFetcher({u: "SYNTHETIC FIXTURE " + u for u in URLS}, fail=[URLS[0]]), robots=FakeRobots(deny=[URLS[1]]))
    rep = r.run("synthetic_test")
    assert rep.status == "partial" and rep.metrics["item_errors"] == 2 and rep.metrics["evidence_created"] == 1
    # everything failing -> failed, exponential back-off, then skipped until due
    with S() as s, s.begin():
        s.execute(text("UPDATE adapter_state SET checkpoint = '{}'::jsonb, next_attempt_at = NULL"))
    bad, _ = runner(fetcher=FakeFetcher(fail=URLS), robots=FakeRobots())
    assert bad.run("synthetic_test").status == "failed"
    assert q("SELECT consecutive_failures FROM adapter_state")[0][0] == 1
    assert bad.run("synthetic_test").reason == "backoff"
    later, _ = runner(fetcher=FakeFetcher(fail=URLS), clock=lambda: NOW + timedelta(minutes=2))
    assert later.run("synthetic_test").status == "failed"
    assert q("SELECT consecutive_failures FROM adapter_state")[0][0] == 2


def test_quota_lease_and_stop(adapter):
    with S() as s, s.begin():
        set_enabled(s, "synthetic_test", True)
    r, _ = runner()
    with S() as s, s.begin():
        s.execute(text("INSERT INTO adapter_state (adapter_key, enabled) VALUES ('synthetic_test', true) "
                       "ON CONFLICT (adapter_key) DO UPDATE SET lease_until = :l, quota_window_start = :n"),
                  {"l": NOW + timedelta(minutes=5), "n": NOW})
    assert r.run("synthetic_test").reason == "busy"
    with S() as s, s.begin():
        s.execute(text("UPDATE adapter_state SET lease_until = :l, quota_used = 10"), {"l": NOW - timedelta(minutes=1)})  # stale lease
    assert r.run("synthetic_test").reason == "quota_exhausted"
    with S() as s, s.begin():
        s.execute(text("UPDATE adapter_state SET quota_used = 9"))
    rep = r.run("synthetic_test")
    assert rep.reason == "quota_exhausted" and rep.metrics["requests"] == 1 and rep.metrics["evidence_created"] == 1
    ev = threading.Event()
    ev.set()
    with S() as s, s.begin():
        s.execute(text("UPDATE adapter_state SET quota_used = 0, quota_window_start = NULL"))
    stopped = AdapterRunner(get_sessionmaker(), lambda spec, max_requests=None: None, settings=SET, now=lambda: NOW, stop=ev)
    assert stopped.run("synthetic_test").metrics["discovered"] == 0


def test_gateway_enforces_robots_quota_and_rate_limit():
    spec = SyntheticAdapter.spec
    sleeps = []
    clock = iter([0.0, 0.0, 0.0, 100.0])
    gw = SafeFetchGateway(FakeFetcher(), FakeRobots(deny=["https://a.example.com/no"]), spec, max_requests=2,
                          sleep=sleeps.append, monotonic=lambda: next(clock))
    with pytest.raises(AccessDenied):
        gw.get("https://a.example.com/no")
    gw.get("https://a.example.com/1")
    gw.get("https://a.example.com/2")
    assert sleeps and sleeps[0] == pytest.approx(0.1)  # 600 requests/minute
    with pytest.raises(Exception, match="synthetic_test"):
        gw.get("https://a.example.com/3")
