"""Pure, deterministic scoring functions (no database access). Same inputs + configuration + evaluation time
=> same output. All scores are 0-100 RANKING scores, not probabilities.

    intent        creator-independent strength of the observable marketing / collaboration signal of an event
    compatibility how well the event's brand fits one creator (category map, semantic similarity, niches/keywords)
    freshness     100 * 2 ** (-age_days / half_life(signal))
    final         0.40 intent + 0.45 compatibility + 0.15 freshness, eligible only above minimum intent and
                  compatibility (so freshness can never compensate for an irrelevant brand or weak signal)
"""

from __future__ import annotations

import math
import re
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from app.matching.config import SIGNAL_PHRASES, ScoringConfig
from app.normalization import normalize_name
from app.taxonomy import CATEGORIES

CATEGORY_LABELS = {c.id: c.label for c in CATEGORIES}


# ------------------------------------------------------------------------------------------- inputs
@dataclass(frozen=True)
class EvidenceItem:
    kind: str                       # stored_article | webpage | search_result
    ref_id: uuid.UUID               # article id or discovery_evidence id
    url: str
    title: str | None
    text: str | None                # summary / verified excerpt (for keyword matching only)
    source_name: str | None
    publisher: str                  # registered source id or host: the unit of independence
    story_key: str                  # items with the same key are copies of one story (syndication)
    published_at: datetime | None
    is_primary: bool                # brand's own site or a press-release source
    brand_in_title: bool


@dataclass(frozen=True)
class EventFacts:
    event_id: uuid.UUID
    brand_id: uuid.UUID
    brand_name: str
    brand_active: bool
    brand_industries: dict[str, str]            # key -> label
    brand_niche_ids: frozenset[uuid.UUID]
    status: str
    origin: str
    signal_type: str | None
    title: str
    description: str | None
    reviewed_facts: tuple[str, ...]              # observed facts of accepted discovery candidates
    first_seen_at: datetime
    event_date: datetime | None
    event_date_source: str | None
    expires_at: datetime | None
    collaboration_confirmed: bool
    unresolved: bool
    min_audience_size: int | None
    evidence: tuple[EvidenceItem, ...]
    # Phase 15B (automatic pipeline). Evidence confidence describes the evidence and is never part of a score.
    observed_fact: str | None = None             # verbatim excerpt of a supporting article
    explicit_open_call: bool = False             # that excerpt explicitly invites creators (observed, not confirmed)
    evidence_confidence: str | None = None       # high | medium | low
    review_source: str | None = None             # manual | auto_policy | discovery_candidate
    brand_provisional: bool = False              # auto-registered brand identity (Phase 15A)
    inferred_industries: frozenset[str] = frozenset()      # industry keys inferred automatically, not curated
    inferred_niche_ids: frozenset[uuid.UUID] = frozenset()  # niches inferred automatically, not curated
    # Phase 15C: who the activity is for and whether it is creator-marketing activity (signals.rules.assess)
    audience: str | None = None                  # consumer | business | mixed | unknown
    marketing_relevance: str | None = None       # direct | plausible | unlikely
    context_industries: dict[str, str] = field(default_factory=dict)  # inferred from THIS event's text (key->label)


@dataclass(frozen=True)
class CreatorFacts:
    creator_id: uuid.UUID
    categories: tuple[str, ...]
    keywords: tuple[str, ...]                   # as entered (normalized for matching here)
    niche_ids: frozenset[uuid.UUID]
    niche_names: dict[uuid.UUID, str]
    audience_size: int                          # SELF-REPORTED; only used against an explicit brand requirement
    content_description: str | None = None      # creator's own description of their content (matching only)


_BUSINESS_AUDIENCE = re.compile(
    r"\b(?:b2b|business(?:es)?|entrepreneur\w*|startups?|founders?|marketing|marketers?|advertising|branding|"
    r"saas|enterprise|careers?|productivity|leadership|management|sales|linkedin|agency|agencies|smes?|msmes?|"
    r"fintech|investing|tech\s+reviews?|developers?|coding|ai\s+tools?)\b")


def serves_business_audience(creator: CreatorFacts) -> tuple[bool, list[str]]:
    """Whether the creator's own profile (keywords, niches, content description) addresses a professional /
    business audience. Business-audience opportunities (tools for marketers, enterprise products) fit them."""
    texts = list(creator.keywords) + list(creator.niche_names.values()) + [creator.content_description or ""]
    hits = sorted({m.group(0) for t in texts for m in _BUSINESS_AUDIENCE.finditer(normalize_name(t))})
    return bool(hits), hits[:5]


@dataclass(frozen=True)
class Similarities:
    event: float | None = None                  # cos(creator, event), same embedding version
    brand: float | None = None                  # cos(creator, brand), same embedding version


@dataclass(frozen=True)
class Taxonomy:
    ancestors: dict[uuid.UUID, frozenset[uuid.UUID]] = field(default_factory=dict)  # niche -> all its ancestors
    names: dict[uuid.UUID, str] = field(default_factory=dict)


def _r(x: float, nd: int = 2) -> float:
    return round(float(x), nd)


def _clamp(x: float, lo: float = 0.0, hi: float = 100.0) -> float:
    return max(lo, min(hi, x))


def contains_term(haystack_normalized: str, term: str) -> bool:
    """Boundary-aware match on normalize_name() text: 'serum' matches 'vitamin c serum', not 'serums'."""
    t = normalize_name(term)
    return bool(t) and f" {t} " in f" {haystack_normalized} "


# ------------------------------------------------------------------------------------------- intent
@dataclass
class IntentResult:
    score: float
    base: float
    signal_type: str
    adjustments: list[dict]
    evidence: dict
    collaboration_confirmed: bool

    def as_dict(self) -> dict:
        return {"score": self.score, "base": self.base, "signal_type": self.signal_type,
                "adjustments": self.adjustments, "evidence": self.evidence,
                "collaboration_confirmed": self.collaboration_confirmed}


def evidence_summary(ev: EventFacts) -> dict:
    stories: dict[str, EvidenceItem] = {}
    for item in sorted(ev.evidence, key=lambda i: (i.published_at is None, i.published_at or ev.first_seen_at,
                                                   str(i.ref_id))):
        stories.setdefault(item.story_key, item)  # earliest copy represents a syndicated story
    verifiable = [i for i in ev.evidence if i.kind in ("stored_article", "webpage")]
    return {
        "items": len(ev.evidence),
        "stored_articles": sum(i.kind == "stored_article" for i in ev.evidence),
        "webpages": sum(i.kind == "webpage" for i in ev.evidence),
        "search_results": sum(i.kind == "search_result" for i in ev.evidence),
        "distinct_stories": len(stories),
        "independent_publishers": len({i.publisher for i in stories.values()}),
        "primary_sources": sum(i.is_primary for i in verifiable),
        "brand_named_in_a_title": any(i.brand_in_title for i in verifiable),
        "verifiable": bool(verifiable),
    }


def intent_score(ev: EventFacts, cfg: ScoringConfig) -> IntentResult:
    signal = ev.signal_type or "general_brand_news"
    base = float(cfg.signal_intent_weights.get(signal, cfg.signal_intent_weights.get("general_brand_news", 10)))
    a = cfg.intent
    summary = evidence_summary(ev)
    adj: list[dict] = []

    def add(code: str, points: float, detail: str) -> None:
        adj.append({"code": code, "points": points, "detail": detail})

    if summary["items"] and not summary["verifiable"]:
        add("snippet_only", a.snippet_only, "only search-result snippets support this event")
    if summary["verifiable"] and not summary["brand_named_in_a_title"]:
        add("indirect_brand_mention", a.indirect_brand_mention, "the brand is not named in any evidence title")
    if summary["primary_sources"]:
        add("primary_source", a.primary_source, "evidence from the brand's own site or a press-release source")
    if summary["independent_publishers"] >= 2:
        add("independent_corroboration", a.independent_corroboration,
            f"{summary['independent_publishers']} independent publishers (counted once, not per article)")
    elif summary["items"]:
        add("single_source", a.single_source, "one publisher only")
    if ev.collaboration_confirmed:
        add("confirmed_creator_collaboration", a.confirmed_creator_collaboration,
            "a reviewer confirmed explicit creator collaboration in the evidence")
    if ev.unresolved:
        add("unresolved_information", a.unresolved_information, "a reviewer flagged contradictory or unresolved information")
    score = _clamp(base + sum(x["points"] for x in adj))
    return IntentResult(_r(score), base, signal, adj, summary, ev.collaboration_confirmed)


# ---------------------------------------------------------------------------------------- freshness
@dataclass
class FreshnessResult:
    score: float
    reference_date: datetime | None
    date_kind: str | None            # event_date | first_published | first_observed
    age_days: float | None
    half_life_days: float
    upcoming: bool
    expired: bool
    notes: list[str]

    def as_dict(self) -> dict:
        return {"score": self.score, "reference_date": self.reference_date.isoformat() if self.reference_date else None,
                "date_kind": self.date_kind, "age_days": None if self.age_days is None else _r(self.age_days),
                "half_life_days": self.half_life_days, "upcoming": self.upcoming, "expired": self.expired,
                "notes": self.notes}


def freshness_score(ev: EventFacts, now: datetime, cfg: ScoringConfig) -> FreshnessResult:
    half_life = cfg.half_life(ev.signal_type or "general_brand_news")
    tolerance = timedelta(hours=cfg.ranking.future_tolerance_hours)
    notes: list[str] = []
    expired = ev.expires_at is not None and ev.expires_at <= now
    if expired:
        notes.append("explicit deadline or campaign end has passed")
    reference, kind, upcoming = None, None, False
    if ev.event_date is not None:
        reference, kind = ev.event_date, "event_date"
        upcoming = ev.event_date > now
    else:
        published = sorted(i.published_at for i in ev.evidence if i.published_at is not None)
        for candidate, candidate_kind in ([(published[0], "first_published")] if published else []) + \
                [(ev.first_seen_at, "first_observed")]:
            if candidate > now + tolerance:
                notes.append(f"{candidate_kind} date lies in the future: ignored as invalid")
                continue
            reference, kind = candidate, candidate_kind
            break
    if reference is None:
        return FreshnessResult(0.0, None, None, None, half_life, False, expired, notes + ["no valid date"])
    age = max(0.0, (now - reference).total_seconds() / 86400)
    if upcoming:
        notes.append("the event date is upcoming")
    score = 100.0 * math.pow(2.0, -age / half_life)
    return FreshnessResult(_r(score), reference, kind, age, half_life, upcoming, expired, notes)


# ------------------------------------------------------------------------------------ compatibility
@dataclass
class CompatibilityResult:
    score: float
    features: dict
    available: list[str]
    missing: list[str]

    def as_dict(self) -> dict:
        return {"score": self.score, "features": self.features, "available": self.available, "missing": self.missing}


def cosine_to_score(cos: float, cfg: ScoringConfig) -> float:
    c = cfg.compatibility
    return _clamp((cos - c.cosine_low) / (c.cosine_high - c.cosine_low) * 100.0)


def event_text_normalized(ev: EventFacts) -> str:
    parts = [ev.title, ev.description or "", *ev.reviewed_facts]
    for item in ev.evidence:
        parts += [item.title or "", item.text or ""]
    return normalize_name(" ".join(parts))


def compatibility_score(creator: CreatorFacts, ev: EventFacts, sims: Similarities, taxonomy: Taxonomy,
                        cfg: ScoringConfig) -> CompatibilityResult:
    c = cfg.compatibility
    features: dict[str, dict] = {}

    # 1. category -> industry (centralized map; exact relation, independent of embeddings).
    # Phase 15C: when the brand's industries are all inferred (or absent) and this event's own text indicates an
    # industry, the event context is used instead: what THIS activity is about outweighs a guessed brand-level
    # label (a technology launch by a brand once mis-labelled 'education'). Context industries stay 'inferred'.
    industries, inferred, source = ev.brand_industries, set(ev.inferred_industries), "brand"
    if ev.context_industries and (not industries or set(industries) <= inferred):
        industries, inferred, source = ev.context_industries, set(ev.context_industries), "event_context"
    if industries:
        best = (0.0, None, None, 0.0)
        for cat in sorted(creator.categories):
            for ind in sorted(industries):
                w = cfg.category_industry_map.get(cat, {}).get(ind, 0.0)
                # an automatically inferred industry counts less than a curated one (it may be wrong)
                eff = w * (c.inferred_industry_factor if ind in inferred else 1.0)
                if eff > best[0]:
                    best = (eff, cat, ind, w)
        features["category"] = {"available": True, "value": _r(best[0] * 100), "mapping_weight": best[3],
                                "creator_category": best[1], "brand_industry": best[2],
                                "industry_inferred": best[2] in inferred, "industry_source": source,
                                # an inferred brand industry independently indicated by this event's own text
                                "context_agrees": best[2] in ev.context_industries and best[2] in ev.brand_industries}
    else:
        features["category"] = {"available": False, "reason": "the brand has no industry classification"}

    # 2. semantic relevance (cosine of same-version embeddings, bounded linear transform)
    if sims.event is not None or sims.brand is not None:
        if sims.event is not None and sims.brand is not None:
            combined = c.event_similarity_share * sims.event + (1 - c.event_similarity_share) * sims.brand
        else:
            combined = sims.event if sims.event is not None else sims.brand
        features["semantic"] = {"available": True, "value": _r(cosine_to_score(combined, cfg)),
                                "event_cosine": None if sims.event is None else _r(sims.event, 4),
                                "brand_cosine": None if sims.brand is None else _r(sims.brand, 4),
                                "combined_cosine": _r(combined, 4)}
    else:
        features["semantic"] = {"available": False, "reason": "no compatible creator/event/brand embeddings"}

    # 3. niches (curated relations only) and creator keywords (boundary-aware, each keyword counted once)
    subs: dict[str, float] = {}
    detail: dict = {}
    if creator.niche_ids and ev.brand_niche_ids:
        exact = sorted(creator.niche_ids & ev.brand_niche_ids, key=str)
        related = sorted({b for b in ev.brand_niche_ids for n in creator.niche_ids
                          if n in taxonomy.ancestors.get(b, ()) or b in taxonomy.ancestors.get(n, ())} - set(exact), key=str)
        curated_exact = [n for n in exact if n not in ev.inferred_niche_ids]
        # an inferred niche (Phase 15A) is worth at most a hierarchical match
        subs["niche"] = c.niche_exact if curated_exact else (c.niche_hierarchical if exact or related else 0.0)
        if exact and not curated_exact:
            detail["niche_inferred"] = True
        detail["exact_niches"] = [taxonomy.names.get(n, str(n)) for n in exact]
        detail["related_niches"] = [taxonomy.names.get(n, str(n)) for n in related]
    if creator.keywords:
        hay = event_text_normalized(ev)
        distinct = sorted({normalize_name(k) for k in creator.keywords if normalize_name(k)})
        matched = [k for k in distinct if contains_term(hay, k)]
        subs["keyword"] = min(1.0, len(matched) / max(1, min(c.keyword_saturation, len(distinct))))
        detail["matched_keywords"] = matched
    if subs:
        features["niche_keyword"] = {"available": True, "value": _r(max(subs.values()) * 100),
                                     "parts": {k: _r(v * 100) for k, v in subs.items()}, **detail}
    else:
        features["niche_keyword"] = {"available": False,
                                     "reason": "no creator niches/keywords (or the brand has no curated niches)"}

    weights = {"category": c.category_weight, "semantic": c.semantic_weight, "niche_keyword": c.niche_keyword_weight}
    available = [k for k in weights if features[k]["available"]]
    missing = [k for k in weights if k not in available]
    if "category" not in available and "semantic" not in available:
        score = 0.0
    else:  # missing-feature policy: renormalize the weights of the available features
        total = sum(weights[k] for k in available)
        score = sum(weights[k] * features[k]["value"] for k in available) / total
        for k in available:
            features[k]["weight_used"] = _r(weights[k] / total, 4)
    return CompatibilityResult(_r(score), features, available, missing)


# ------------------------------------------------------------------------------------------- final
EXPIRY_CODES = frozenset({"expired_deadline", "no_longer_actionable"})


@dataclass
class Evaluation:
    event_id: uuid.UUID
    brand_id: uuid.UUID
    intent: IntentResult
    compatibility: CompatibilityResult
    freshness: FreshnessResult
    score: float
    tier: str
    eligible: bool
    reasons: list[str]
    explanations: list[dict]
    breakdown: dict

    @property
    def expired(self) -> bool:
        return bool(EXPIRY_CODES & set(self.reasons))

    def sort_key(self) -> tuple:
        ref = self.freshness.reference_date.timestamp() if self.freshness.reference_date else 0.0
        return (-self.score, -self.intent.score, -self.compatibility.score, -ref, str(self.event_id))


def event_eligibility(ev: EventFacts, intent: IntentResult, fresh: FreshnessResult, cfg: ScoringConfig) -> list[str]:
    """Creator-independent exclusion reasons (empty list = the event may be recommended)."""
    reasons = []
    if ev.status != "accepted":
        reasons.append("event_not_accepted")
    if not ev.brand_active:
        reasons.append("brand_inactive")
    if not ev.signal_type:
        reasons.append("no_signal_type")
    if not intent.evidence["items"]:
        reasons.append("no_evidence")
    if fresh.expired:
        reasons.append("expired_deadline")
    if fresh.reference_date is None:
        reasons.append("no_valid_date")
    elif fresh.score < cfg.ranking.min_freshness:
        reasons.append("no_longer_actionable")
    if intent.score < cfg.ranking.min_intent:
        reasons.append("below_min_intent")
    return reasons


def evaluate(creator: CreatorFacts, ev: EventFacts, sims: Similarities, taxonomy: Taxonomy, now: datetime,
             cfg: ScoringConfig, intent: IntentResult | None = None) -> Evaluation:
    intent = intent or intent_score(ev, cfg)
    fresh = freshness_score(ev, now, cfg)
    compat = compatibility_score(creator, ev, sims, taxonomy, cfg)
    r = cfg.ranking
    reasons = event_eligibility(ev, intent, fresh, cfg)
    if "category" not in compat.available and "semantic" not in compat.available:
        reasons.append("insufficient_features")
    if compat.score < r.min_compatibility:
        reasons.append("below_min_compatibility")
    if ev.min_audience_size is not None and creator.audience_size < ev.min_audience_size:
        reasons.append("audience_requirement_not_met")
    reasons += fit_reasons(creator, ev, compat, cfg)
    contributions = {"intent": _r(r.intent_weight * intent.score), "compatibility": _r(r.compatibility_weight * compat.score),
                     "freshness": _r(r.freshness_weight * fresh.score)}
    score = _r(sum(contributions.values()))
    eligible = not reasons
    # an excluded opportunity is never presented as a priority, whatever its arithmetic score
    tier = "low" if not eligible else "high" if score >= r.tier_high else "medium" if score >= r.tier_medium else "low"
    explanations = explain(creator, ev, intent, compat, fresh, taxonomy)
    rationale = build_rationale(creator, ev, compat, cfg, eligible, reasons)
    breakdown = {
        "scoring_version": cfg.version, "config_fingerprint": cfg.fingerprint(), "evaluated_at": now.isoformat(),
        "formula": f"{r.intent_weight} * intent + {r.compatibility_weight} * compatibility + {r.freshness_weight} * freshness",
        "final": {"score": score, "tier": tier, "eligible": eligible, "reasons": reasons,
                  "thresholds": {"min_intent": r.min_intent, "min_compatibility": r.min_compatibility}},
        "contributions": contributions,
        "intent": intent.as_dict(), "compatibility": compat.as_dict(), "freshness": fresh.as_dict(),
        "explanations": explanations,
        "rationale": rationale,
        "evidence_refs": [{"kind": i.kind, "id": str(i.ref_id)} for i in ev.evidence],
        "note": "Ranking scores, not probabilities of sponsorship, collaboration or revenue.",
    }
    return Evaluation(ev.event_id, ev.brand_id, intent, compat, fresh, score, tier, eligible, reasons,
                      explanations, breakdown)


def has_rationale(compat: CompatibilityResult, cfg: ScoringConfig) -> tuple[bool, str | None]:
    """A specific, evidence-backed reason this creator fits (Phase 15C), not only a broad category overlap."""
    c, f = cfg.compatibility, compat.features
    nk = f.get("niche_keyword", {})
    if nk.get("available") and nk.get("value", 0) > 0:
        return True, "niche_or_keyword"
    sem = f.get("semantic", {})
    if sem.get("available") and sem.get("value", 0) >= c.rationale_min_semantic:
        return True, "semantic_relevance"
    cat = f.get("category", {})
    strong_map = (cat.get("mapping_weight") or 0) >= c.rationale_min_category_weight
    if cat.get("available") and not cat.get("industry_inferred") and strong_map:
        return True, "curated_industry_fit"
    if cat.get("available") and cat.get("context_agrees") and strong_map:
        return True, "corroborated_industry_fit"  # brand enrichment and the event text agree independently
    return False, None


RATIONALE_VERSION = "r1"
REASON_LABELS = {
    "not_creator_marketing_activity": "The activity is not plausibly creator marketing (e.g. operational or industrial).",
    "audience_mismatch_business": "The activity targets businesses and your profile does not address a business audience.",
    "broad_category_only": "Only a broad category overlap: no specific evidence-backed fit.",
    "below_min_compatibility": "Compatibility is below the minimum.",
    "below_min_intent": "The sponsorship signal is too weak.",
    "insufficient_features": "Not enough profile or brand information to judge fit.",
    "audience_requirement_not_met": "The brand's stated audience-size requirement is not met.",
    "event_not_accepted": "The opportunity is no longer accepted.",
    "expired_deadline": "The deadline has passed.",
    "no_longer_actionable": "The opportunity is too old to act on.",
    "no_valid_date": "No reliable date for the opportunity.",
    "brand_inactive": "The brand is no longer active.",
    "no_signal_type": "No sponsorship signal was established.",
    "no_evidence": "No supporting evidence is stored.",
}


def build_rationale(creator: CreatorFacts, ev: EventFacts, compat: CompatibilityResult, cfg: ScoringConfig,
                    eligible: bool, reasons: list[str]) -> dict:
    """Phase 15D: the structured, versioned basis of the recommendation, built ONLY from the scoring inputs that
    were actually used (features, thresholds, event classification). Persisted in the lead's score_breakdown."""
    c, f = cfg.compatibility, compat.features
    ok, basis = has_rationale(compat, cfg)
    supporting = []
    sem = f.get("semantic", {})
    if sem.get("available"):
        supporting.append({"feature": "semantic", "value": sem.get("value"), "threshold": c.rationale_min_semantic,
                           "met": sem.get("value", 0) >= c.rationale_min_semantic,
                           "event_cosine": sem.get("event_cosine"), "brand_cosine": sem.get("brand_cosine")})
    else:
        supporting.append({"feature": "semantic", "available": False, "met": False})
    cat = f.get("category", {})
    if cat.get("available"):
        strong = (cat.get("mapping_weight") or 0) >= c.rationale_min_category_weight
        supporting.append({"feature": "category", "creator_category": cat.get("creator_category"),
                           "brand_industry": cat.get("brand_industry"), "mapping_weight": cat.get("mapping_weight"),
                           "threshold": c.rationale_min_category_weight, "industry_source": cat.get("industry_source"),
                           "industry_inferred": cat.get("industry_inferred"), "context_agrees": cat.get("context_agrees"),
                           "met": strong and (not cat.get("industry_inferred") or bool(cat.get("context_agrees")))})
    nk = f.get("niche_keyword", {})
    if nk.get("available"):
        supporting.append({"feature": "niche_keyword", "exact_niches": nk.get("exact_niches") or [],
                           "related_niches": nk.get("related_niches") or [],
                           "matched_keywords": nk.get("matched_keywords") or [], "met": nk.get("value", 0) > 0})
    business, terms = serves_business_audience(creator)
    return {
        "version": RATIONALE_VERSION, "scoring_version": cfg.version, "eligible": eligible,
        "basis": basis if ok else None, "supporting": supporting,
        "event": {"signal_type": ev.signal_type, "audience": ev.audience,
                  "marketing_relevance": ev.marketing_relevance, "review_source": ev.review_source},
        "audience_fit": {"business_event": ev.audience == "business", "creator_serves_business": business,
                         "matched_terms": terms},
        "exclusions": [{"code": r, "label": REASON_LABELS.get(r, r.replace("_", " "))} for r in reasons],
    }


def fit_reasons(creator: CreatorFacts, ev: EventFacts, compat: CompatibilityResult, cfg: ScoringConfig) -> list[str]:
    """Creator-specific exclusions added in m15.2. Manually reviewed events keep the reviewer's judgement on
    relevance, but still need audience fit and a rationale."""
    out = []
    if ev.marketing_relevance == "unlikely" and ev.review_source != "manual":
        out.append("not_creator_marketing_activity")
    if ev.audience == "business" and not serves_business_audience(creator)[0]:
        out.append("audience_mismatch_business")
    if not has_rationale(compat, cfg)[0] and compat.score >= cfg.ranking.min_compatibility:
        out.append("broad_category_only")
    return out


# ------------------------------------------------------------------------------------- explanations
def explain(creator: CreatorFacts, ev: EventFacts, intent: IntentResult, compat: CompatibilityResult,
            fresh: FreshnessResult, taxonomy: Taxonomy) -> list[dict]:
    """Template sentences built only from stored facts and computed features (no LLM, no persuasion).
    kind: observed_fact (what the evidence says) | inferred_relevance (why it may fit you) | timing | caveat."""
    out: list[dict] = []
    signal = ev.signal_type or "general_brand_news"
    phrase = SIGNAL_PHRASES.get(signal, "was in the news")
    first = min(ev.evidence, key=lambda i: (i.published_at is None, i.published_at or fresh.reference_date or ev.first_seen_at,
                                            str(i.ref_id)), default=None)
    where = f" ({first.source_name or first.publisher}{', ' + first.published_at.date().isoformat() if first.published_at else ''})" \
        if first else ""
    out.append({"kind": "observed_fact", "text": f"{ev.brand_name} {phrase}: “{ev.title}”{where}."})
    if ev.observed_fact and ev.observed_fact.strip() != ev.title.strip():
        out.append({"kind": "observed_fact", "text": f"The source says: “{ev.observed_fact[:400]}”"})
    for fact in ev.reviewed_facts[:2]:
        out.append({"kind": "observed_fact", "text": f"Reviewed observation: {fact}"})
    if intent.collaboration_confirmed:
        out.append({"kind": "observed_fact",
                    "text": "A reviewer confirmed from the evidence that the brand is explicitly seeking creator collaboration."})
    elif ev.explicit_open_call:
        out.append({"kind": "observed_fact",
                    "text": "The quoted source explicitly invites creators to apply or take part."})
        out.append({"kind": "caveat", "text": "The open call was detected automatically from the source text and has "
                    "not been confirmed by a reviewer; check the source before applying."})
    else:
        out.append({"kind": "caveat", "text": f"No evidence that {ev.brand_name} is seeking creator sponsorships: this "
                    f"is a {signal.replace('_', ' ')} signal, not confirmed sponsorship intent."})
    f = compat.features
    if f["category"].get("available") and f["category"]["value"] > 0:
        cat, ind = f["category"]["creator_category"], f["category"]["brand_industry"]
        out.append({"kind": "inferred_relevance",
                    "text": f"Your {CATEGORY_LABELS.get(cat, cat)} category aligns with the brand's "
                            f"{ev.brand_industries.get(ind, ind)} industry (mapping weight {f['category']['mapping_weight']})."})
    if f["semantic"].get("available"):
        level = "strongly" if f["semantic"]["value"] >= 70 else "moderately" if f["semantic"]["value"] >= 40 else "weakly"
        out.append({"kind": "inferred_relevance",
                    "text": f"The brand and event text is {level} similar to your profile "
                            f"(cosine {f['semantic']['combined_cosine']}; a similarity, not a probability)."})
    nk = f["niche_keyword"]
    if nk.get("available"):
        if nk.get("exact_niches"):
            out.append({"kind": "inferred_relevance",
                        "text": f"The brand is linked to a niche you selected: {', '.join(nk['exact_niches'])}."})
        elif nk.get("related_niches"):
            out.append({"kind": "inferred_relevance",
                        "text": f"The brand's niche is related to yours in the taxonomy: {', '.join(nk['related_niches'])}."})
        if nk.get("matched_keywords"):
            out.append({"kind": "inferred_relevance",
                        "text": f"The event mentions your keywords: {', '.join(nk['matched_keywords'])}."})
    if fresh.reference_date is not None:
        when = {"event_date": "event date", "first_published": "first published", "first_observed": "first observed"}
        if fresh.upcoming:
            out.append({"kind": "timing", "text": f"Upcoming: event date {fresh.reference_date.date().isoformat()}."})
        else:
            out.append({"kind": "timing", "text": f"{when[fresh.date_kind]} {fresh.reference_date.date().isoformat()} "
                        f"({fresh.age_days:.0f} days ago; freshness {fresh.score:.0f}/100)."})
    if ev.expires_at is not None:
        out.append({"kind": "timing", "text": f"Deadline / campaign end: {ev.expires_at.date().isoformat()}."})
    if intent.evidence["independent_publishers"] < 2 and intent.evidence["items"]:
        out.append({"kind": "caveat", "text": "Reported by a single publisher."})
    if ev.unresolved:
        out.append({"kind": "caveat", "text": "A reviewer noted unresolved or contradictory information."})
    if ev.review_source == "auto_policy":
        out.append({"kind": "caveat", "text": f"Selected automatically from the evidence (evidence confidence: "
                    f"{ev.evidence_confidence or 'unknown'}); not reviewed by a person."})
    if ev.brand_provisional:
        out.append({"kind": "caveat", "text": f"{ev.brand_name} was identified automatically from news coverage; "
                    "its official website and details are not verified."})
    if f["category"].get("industry_inferred"):
        out.append({"kind": "caveat", "text": "The brand's industry was inferred automatically and may be wrong; it "
                    "counts less in this match."})
    if compat.missing:
        out.append({"kind": "caveat", "text": f"Not scored (information unavailable): {', '.join(compat.missing)}."})
    return out
