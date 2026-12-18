"""Pure scoring functions (no database): intent, evidence quality, freshness, compatibility, final score,
thresholds, tiers, explanations and the versioned configuration. All inputs are SYNTHETIC."""

from __future__ import annotations

import dataclasses
import uuid
from datetime import UTC, datetime, timedelta

import pytest

from app.matching.config import DEFAULT_CONFIG, RankingConfig, ScoringConfig
from app.matching.scoring import (
    CreatorFacts,
    EventFacts,
    EvidenceItem,
    Similarities,
    Taxonomy,
    compatibility_score,
    contains_term,
    cosine_to_score,
    evaluate,
    freshness_score,
    intent_score,
)

NOW = datetime(2026, 12, 18, 12, 0, tzinfo=UTC)
CFG = DEFAULT_CONFIG
SKIN, ORGANIC, HAIR = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
TAX = Taxonomy(ancestors={SKIN: frozenset(), ORGANIC: frozenset({SKIN}), HAIR: frozenset()},
               names={SKIN: "Skincare", ORGANIC: "Organic Skincare", HAIR: "Haircare"})


def item(*, kind="stored_article", publisher="source:a", story=None, days=2.0, primary=False, titled=True,
         title="Glowleaf launches serum", text=None, published=True) -> EvidenceItem:
    ref = uuid.uuid4()
    return EvidenceItem(kind, ref, f"https://fixtures.example.com/{ref}", title, text, "Synthetic", publisher,
                        story or f"article:{ref}", NOW - timedelta(days=days) if published else None, primary, titled)


def event(signal="product_launch", evidence=None, **kw) -> EventFacts:
    base = dict(event_id=uuid.uuid4(), brand_id=uuid.uuid4(), brand_name="Glowleaf", brand_active=True,
                brand_industries={"beauty_personal_care": "Beauty and Personal Care"},
                brand_niche_ids=frozenset({ORGANIC}), status="accepted", origin="article_grouping",
                signal_type=signal, title="Glowleaf launches vitamin C serum", description=None, reviewed_facts=(),
                first_seen_at=NOW - timedelta(days=2), event_date=None, event_date_source=None, expires_at=None,
                collaboration_confirmed=False, unresolved=False, min_audience_size=None,
                evidence=tuple(evidence if evidence is not None else [item()]))
    return EventFacts(**(base | kw))


def creator(categories=("beauty",), keywords=(), niches=frozenset(), audience=5000) -> CreatorFacts:
    return CreatorFacts(uuid.uuid4(), tuple(categories), tuple(keywords), frozenset(niches), {}, audience)


# --------------------------------------------------------------------------------------- config
def test_config_fingerprint_is_pinned():
    """Changing any weight, threshold or map must be a deliberate new scoring version."""
    assert CFG.version == "m15.2"
    assert CFG.fingerprint() == "0be8bcfc46263c5a"


def test_config_weights_validated():
    with pytest.raises(ValueError):
        ScoringConfig(ranking=RankingConfig(intent_weight=0.5, compatibility_weight=0.45, freshness_weight=0.15))
    with pytest.raises(ValueError):
        ScoringConfig(ranking=RankingConfig(intent_weight=-0.1, compatibility_weight=0.95, freshness_weight=0.15))


def test_signal_weights_match_spec():
    w = CFG.signal_intent_weights
    assert (w["public_creator_recruitment"], w["explicit_collaboration_invitation"], w["influencer_campaign"],
            w["marketing_campaign"], w["product_launch"], w["seasonal_promotion"], w["brand_partnership"],
            w["market_expansion"], w["funding_announcement"], w["general_brand_news"]) == (95, 90, 80, 70, 60, 55, 50,
                                                                                             45, 35, 10)


# --------------------------------------------------------------------------------------- intent
def test_intent_base_and_single_source():
    r = intent_score(event("product_launch"), CFG)
    assert r.base == 60 and r.score == 60
    assert not r.collaboration_confirmed


def test_launch_funding_expansion_never_imply_collaboration():
    for sig in ("product_launch", "funding_announcement", "market_expansion"):
        r = intent_score(event(sig), CFG)
        assert not r.collaboration_confirmed and r.score < 70


def test_snippet_only_penalized():
    r = intent_score(event(evidence=[item(kind="search_result")]), CFG)
    assert r.score == 40 and any(a["code"] == "snippet_only" for a in r.adjustments)


def test_primary_source_and_indirect_mention():
    assert intent_score(event(evidence=[item(primary=True)]), CFG).score == 65
    assert intent_score(event(evidence=[item(titled=False)]), CFG).score == 55


def test_syndicated_copies_do_not_inflate():
    same_story = [item(publisher=f"source:{i}", story="article:x") for i in range(5)]
    r = intent_score(event(evidence=same_story), CFG)
    assert r.evidence["distinct_stories"] == 1 and r.evidence["independent_publishers"] == 1 and r.score == 60


def test_corroboration_is_flat_not_per_article():
    two = intent_score(event(evidence=[item(publisher="source:a"), item(publisher="source:b")]), CFG).score
    many = intent_score(event(evidence=[item(publisher=f"source:{i}") for i in range(8)]), CFG).score
    same_pub = intent_score(event(evidence=[item(publisher="source:a") for _ in range(6)]), CFG).score
    assert two == many == 65 and same_pub == 60


def test_confirmed_unresolved_and_clamp():
    assert intent_score(event("public_creator_recruitment", collaboration_confirmed=True), CFG).score == 100
    assert intent_score(event("product_launch", unresolved=True), CFG).score == 40
    assert intent_score(event("general_brand_news", evidence=[item(kind="search_result")], unresolved=True),
                        CFG).score == 0


def test_intent_is_creator_independent_and_deterministic():
    ev = event()
    assert intent_score(ev, CFG).as_dict() == intent_score(ev, CFG).as_dict()


# ------------------------------------------------------------------------------------ freshness
@pytest.mark.parametrize("signal,half", [("public_creator_recruitment", 7), ("seasonal_promotion", 7),
                                         ("influencer_campaign", 14), ("product_launch", 21),
                                         ("market_expansion", 30), ("funding_announcement", 45)])
def test_half_lives(signal, half):
    ev = event(signal, evidence=[item(days=half)], first_seen_at=NOW - timedelta(days=half))
    assert freshness_score(ev, NOW, CFG).score == 50.0


def test_default_half_life():
    assert CFG.half_life("something_new") == CFG.default_half_life_days == 14


def test_reference_date_order_and_labels():
    known = event(event_date=NOW - timedelta(days=1), event_date_source="reviewer", evidence=[item(days=10)])
    assert freshness_score(known, NOW, CFG).date_kind == "event_date"
    published = event(evidence=[item(days=3), item(days=9)], first_seen_at=NOW - timedelta(days=1))
    f = freshness_score(published, NOW, CFG)
    assert f.date_kind == "first_published" and round(f.age_days) == 9  # earliest: a repeat does not reset
    undated = event(evidence=[item(published=False)], first_seen_at=NOW - timedelta(days=4))
    assert freshness_score(undated, NOW, CFG).date_kind == "first_observed"


def test_future_dates():
    upcoming = event(event_date=NOW + timedelta(days=5), event_date_source="reviewer")
    f = freshness_score(upcoming, NOW, CFG)
    assert f.upcoming and f.score == 100.0
    bad = event(evidence=[item(days=-3)], first_seen_at=NOW - timedelta(days=1))
    f = freshness_score(bad, NOW, CFG)
    assert f.date_kind == "first_observed" and any("future" in n for n in f.notes)
    all_bad = event(evidence=[item(days=-3)], first_seen_at=NOW + timedelta(days=3))
    f = freshness_score(all_bad, NOW, CFG)
    assert f.reference_date is None and f.score == 0


def test_expiry_independent_of_freshness():
    ev = event("public_creator_recruitment", collaboration_confirmed=True, expires_at=NOW - timedelta(hours=1),
               evidence=[item(days=0.5)])
    r = evaluate(creator(), ev, Similarities(0.5, 0.5), TAX, NOW, CFG)
    assert r.freshness.score > 90 and not r.eligible and "expired_deadline" in r.reasons and r.expired


def test_stale_event_not_actionable():
    ev = event("public_creator_recruitment", evidence=[item(days=60)], first_seen_at=NOW - timedelta(days=60))
    r = evaluate(creator(), ev, Similarities(0.5, 0.5), TAX, NOW, CFG)
    assert "no_longer_actionable" in r.reasons


# --------------------------------------------------------------------------------- compatibility
def test_cosine_transform_bounds():
    assert cosine_to_score(-0.5, CFG) == 0 and cosine_to_score(0.10, CFG) == 0
    assert cosine_to_score(0.35, CFG) == pytest.approx(50) and cosine_to_score(0.60, CFG) == 100 and cosine_to_score(0.99, CFG) == 100


def test_category_mapping_and_semantic_combination():
    r = compatibility_score(creator(), event(), Similarities(event=0.6, brand=0.1), TAX, CFG)
    f = r.features
    assert f["category"]["value"] == 100
    assert f["semantic"]["combined_cosine"] == pytest.approx(0.6 * 0.6 + 0.4 * 0.1)
    gaming = compatibility_score(creator(("gaming",)), event(), Similarities(), TAX, CFG)
    assert gaming.features["category"]["value"] == 0


def test_missing_features_renormalized_not_penalized():
    full = compatibility_score(creator(keywords=["serum"]), event(), Similarities(0.6, 0.6), TAX, CFG)
    no_kw = compatibility_score(creator(), event(brand_niche_ids=frozenset()), Similarities(0.6, 0.6), TAX, CFG)
    assert no_kw.missing == ["niche_keyword"] and no_kw.score == 100 and full.score == 100
    assert no_kw.features["category"]["weight_used"] == pytest.approx(0.35 / 0.8, abs=1e-4)
    none = compatibility_score(creator(), event(brand_industries={}), Similarities(), TAX, CFG)
    assert none.score == 0 and set(none.missing) >= {"category", "semantic"}


def test_insufficient_features_ineligible():
    ev = event("public_creator_recruitment", brand_industries={}, collaboration_confirmed=True)
    r = evaluate(creator(keywords=["serum"]), ev, Similarities(), TAX, NOW, CFG)
    assert "insufficient_features" in r.reasons and not r.eligible


def test_niche_exact_and_hierarchical():
    exact = compatibility_score(creator(niches={ORGANIC}), event(), Similarities(), TAX, CFG)
    parent = compatibility_score(creator(niches={SKIN}), event(), Similarities(), TAX, CFG)
    other = compatibility_score(creator(niches={HAIR}), event(), Similarities(), TAX, CFG)
    assert exact.features["niche_keyword"]["parts"]["niche"] == 100
    assert parent.features["niche_keyword"]["parts"]["niche"] == 60
    assert other.features["niche_keyword"]["parts"]["niche"] == 0


def test_keyword_boundaries_and_no_double_counting():
    assert contains_term("vitamin c serum launch", "Serum") and not contains_term("serums launch", "serum")
    assert not contains_term("glowleafing", "glowleaf")
    ev = event(title="Glowleaf launches serum serum serum", evidence=[item(title="Serum news", text="serum again")])
    r = compatibility_score(creator(keywords=["serum", "SERUM", "sunscreen", "lipstick"]), ev, Similarities(), TAX, CFG)
    nk = r.features["niche_keyword"]
    assert nk["matched_keywords"] == ["serum"] and nk["parts"]["keyword"] == pytest.approx(100 / 3, abs=0.01)
    # niche and keyword are combined with max(), never added
    both = compatibility_score(creator(keywords=["serum"], niches={ORGANIC}), event(), Similarities(), TAX, CFG)
    assert both.features["niche_keyword"]["value"] == 100


# ------------------------------------------------------------------------------------ final score
def test_final_formula_and_tiers():
    r = evaluate(creator(), event("public_creator_recruitment", collaboration_confirmed=True),
                 Similarities(0.6, 0.6), TAX, NOW, CFG)
    c = r.breakdown["contributions"]
    assert r.score == pytest.approx(c["intent"] + c["compatibility"] + c["freshness"], abs=0.02)
    assert c["intent"] == pytest.approx(0.40 * r.intent.score, abs=0.01)
    assert r.tier == "high" and r.eligible
    assert "probabilit" in r.breakdown["note"]


def test_thresholds_freshness_cannot_rescue_irrelevant_brand():
    fintech = event("public_creator_recruitment", collaboration_confirmed=True,
                    brand_industries={"finance_fintech": "Finance"}, brand_niche_ids=frozenset(),
                    evidence=[item(days=0)])
    r = evaluate(creator(), fintech, Similarities(0.05, 0.05), TAX, NOW, CFG)
    assert r.intent.score == 100 and r.freshness.score == 100
    assert not r.eligible and "below_min_compatibility" in r.reasons and r.tier == "low"


def test_weak_intent_excluded():
    r = evaluate(creator(), event("general_brand_news"), Similarities(0.6, 0.6), TAX, NOW, CFG)
    assert "below_min_intent" in r.reasons


def test_audience_requirement_only_when_explicit():
    ev = event("public_creator_recruitment", min_audience_size=50_000)
    assert "audience_requirement_not_met" in evaluate(creator(audience=10_000), ev, Similarities(0.6, 0.6), TAX, NOW,
                                                      CFG).reasons
    assert evaluate(creator(audience=100), event("public_creator_recruitment"), Similarities(0.6, 0.6), TAX, NOW,
                    CFG).eligible


def test_deterministic_and_tie_break():
    ev = event()
    a = evaluate(creator(), ev, Similarities(0.4, 0.4), TAX, NOW, CFG)
    b = evaluate(creator(), ev, Similarities(0.4, 0.4), TAX, NOW, CFG)
    assert a.breakdown["final"] == b.breakdown["final"] and a.score == b.score
    twins = [evaluate(creator(), dataclasses.replace(ev, event_id=uuid.UUID(int=i)), Similarities(0.4, 0.4), TAX, NOW,
                      CFG) for i in (3, 1, 2)]
    assert [str(t.event_id) for t in sorted(twins, key=lambda e: e.sort_key())] == sorted(str(t.event_id) for t in twins)


# ------------------------------------------------------------------------------------ explanations
def test_explanations_separate_fact_from_inference_and_never_claim_sponsorship():
    r = evaluate(creator(keywords=["serum"]), event("product_launch"), Similarities(0.5, 0.5), TAX, NOW, CFG)
    kinds = {e["kind"] for e in r.explanations}
    assert {"observed_fact", "inferred_relevance", "timing", "caveat"} <= kinds
    text = " ".join(e["text"] for e in r.explanations).lower()
    assert "no evidence that glowleaf is seeking creator sponsorships" in text
    assert "wants to sponsor you" not in text and "probability" not in text.replace("not a probability", "")
    confirmed = evaluate(creator(), event("public_creator_recruitment", collaboration_confirmed=True),
                         Similarities(0.5, 0.5), TAX, NOW, CFG)
    assert any("explicitly seeking creator collaboration" in e["text"] for e in confirmed.explanations)
    assert r.breakdown["evidence_refs"] and all("id" in x for x in r.breakdown["evidence_refs"])
