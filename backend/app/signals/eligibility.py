"""Automatic event eligibility: a pure function of an event's classified evidence and the versioned policy.

Outcomes (events.status, review_source='auto_policy'):
  accepted   the responsible brand's activity is explicit enough and fresh: may become creator leads
  candidate  plausible but not established (single moderate source, LLM-only evidence, suspected duplicate
             brand, unconfirmed provisional identity, context signal without corroboration, inactive brand)
  rejected   no meaningful signal for this brand, the brand is not the responsible party, expired or stale,
             or (Phase 15C) the activity is not creator-marketing activity (operational / industrial / corporate
             finance news)

Each decision also carries the event's audience (consumer / business / mixed / unknown) and marketing relevance
(direct / plausible / unlikely); business-audience events are no longer held back: matching decides which
creators they fit (audience-aware compatibility).

Evidence confidence (high / medium / low) describes the EVIDENCE, never the recommendation: it is stored and shown,
and is not part of any lead score.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from app.signals.config import EligibilityPolicy
from app.signals.rules import CONTEXT_SIGNALS, SIGNAL_PRIORITY, STRENGTH_RANK

NON_RESPONSIBLE_ROLES = frozenset({"agency", "publisher", "venue", "partner", "parent"})


@dataclass(frozen=True)
class MemberEvidence:
    article_id: uuid.UUID
    published_at: datetime | None
    story_key: str
    publisher: str
    classified: bool
    signal_type: str | None
    strength: str
    brand_role: str
    method: str
    quote: str | None
    quote_field: str | None
    explicit_open_call: bool
    brand_named: bool            # the brand is named in the quote or the article title
    event_date: datetime | None
    expires_at: datetime | None
    reasons: tuple[str, ...] = ()
    audience: str | None = None          # consumer | business | mixed | unknown (rules.assess)
    marketing_relevance: str | None = None  # direct | plausible | unlikely
    relevance_cues: dict = field(default_factory=dict, hash=False, compare=False)

    @property
    def meaningful(self) -> bool:
        return self.signal_type is not None and self.brand_role in ("primary", "co_primary") \
            and STRENGTH_RANK.get(self.strength, 0) >= STRENGTH_RANK["moderate"]


@dataclass(frozen=True)
class EventEvidence:
    event_id: uuid.UUID
    brand_active: bool
    brand_provisional: bool
    identity_conflicts: tuple[str, ...]
    members: tuple[MemberEvidence, ...]


@dataclass
class Decision:
    status: str
    reasons: list[str]
    confidence: str | None = None
    best: MemberEvidence | None = None
    independent_stories: int = 0
    details: dict = field(default_factory=dict)
    audience: str | None = None
    marketing_relevance: str | None = None
    relevance_reasons: list[str] = field(default_factory=list)


RELEVANCE_RANK = {"unlikely": 0, "plausible": 1, "direct": 2}


def _audience(members: list[MemberEvidence]) -> str:
    seen = {m.audience for m in members if m.audience and m.audience != "unknown"}
    if "mixed" in seen or {"consumer", "business"} <= seen:
        return "mixed"
    return next(iter(seen)) if seen else "unknown"


def _relevance(members: list[MemberEvidence]) -> tuple[str, list[str]]:
    rated = [m for m in members if m.marketing_relevance]
    if not rated:
        return "plausible", []
    top = max(rated, key=lambda m: RELEVANCE_RANK.get(m.marketing_relevance, 1))
    reasons = []
    for kind in ("creator", "operational", "industrial", "business", "consumer"):
        for cue in (top.relevance_cues or {}).get(kind, [])[:3]:
            reasons.append(f"{kind}:{cue}")
    return top.marketing_relevance, reasons


def _rank(m: MemberEvidence) -> tuple:
    return (STRENGTH_RANK.get(m.strength, 0), SIGNAL_PRIORITY.get(m.signal_type or "", 0), m.quote_field == "title",
            m.published_at.timestamp() if m.published_at else 0.0, str(m.article_id))


def decide(ev: EventEvidence, policy: EligibilityPolicy, now: datetime) -> Decision | None:
    """None = some supporting article is not classified yet (decide later)."""
    if any(not m.classified for m in ev.members):
        return None
    members = list(ev.members)
    if not members:
        return Decision("rejected", ["no_linked_evidence"])
    meaningful = [m for m in members if m.meaningful]
    if not meaningful:
        roles = {m.brand_role for m in members}
        if roles & NON_RESPONSIBLE_ROLES and not roles & {"primary", "co_primary"}:
            return Decision("rejected", ["brand_not_responsible"] + [f"role_{r}" for r in sorted(roles & NON_RESPONSIBLE_ROLES)])
        detail = sorted({r for m in members for r in m.reasons
                         if r in ("appointment_or_executive_move", "corporate_news", "no_signal_pattern",
                                  "brand_not_found_in_text")})
        weak = any(m.signal_type and m.strength == "weak" for m in members) or any(m.strength == "weak" for m in members)
        return Decision("rejected", ["no_meaningful_signal"] + (["weak_signal_only"] if weak else []) + detail)

    best = max(meaningful, key=_rank)
    # Independence: one vote per story (syndicated copies share a story key), counted per publisher.
    first_by_story: dict[str, MemberEvidence] = {}
    for m in sorted(meaningful, key=lambda m: (m.published_at is None, m.published_at or now, str(m.article_id))):
        first_by_story.setdefault(m.story_key, m)
    independent = len({m.publisher for m in first_by_story.values()})
    newest = max((m.published_at for m in members if m.published_at), default=None)

    if best.strength == "strong" and (independent >= 2 or best.quote_field == "title"):
        confidence = "high"
    elif best.strength == "strong" or independent >= policy.moderate_min_independent_stories:
        confidence = "medium"
    else:
        confidence = "low"
    details = {"independent_stories": independent, "supporting_articles": len(members),
               "meaningful_articles": len(meaningful)}
    audience = _audience(meaningful)
    relevance, relevance_reasons = _relevance(meaningful)

    def out(status: str, reasons: list[str]) -> Decision:
        return Decision(status, reasons, confidence, best, independent, details, audience, relevance,
                        relevance_reasons)

    expires = best.expires_at
    if expires is not None and expires <= now:
        return out("rejected", ["expired"])
    if newest is not None and now - newest > timedelta(days=policy.max_evidence_age_days):
        return out("rejected", ["stale_evidence"])
    if policy.reject_unlikely_marketing and relevance == "unlikely":
        return out("rejected", ["not_creator_marketing_activity"] + relevance_reasons)

    pending: list[str] = []
    if not ev.brand_active:
        pending.append("brand_inactive")
    pending += [f"suspected_duplicate_brand:{n}" for n in ev.identity_conflicts]
    if ev.brand_provisional and policy.provisional_requires_named_brand and not any(
            m.brand_named for m in meaningful):
        pending.append("provisional_identity_unconfirmed")
    if all(m.method == "llm" for m in meaningful) and independent < 2:
        pending.append("llm_only_single_source")
    strong_enough = STRENGTH_RANK[best.strength] >= STRENGTH_RANK[policy.single_source_min_strength]
    if not strong_enough and independent < policy.moderate_min_independent_stories:
        pending.append("single_source_moderate_signal")
    if best.signal_type in CONTEXT_SIGNALS and policy.context_signals_need_high_confidence and confidence != "high":
        pending.append("context_signal_needs_corroboration")
    if pending:
        return out("candidate", pending)
    basis = "corroborated" if independent >= 2 else "strong_single_source"
    return out("accepted", [basis, f"{best.signal_type}:{best.brand_role}", f"relevance:{relevance}",
                            f"audience:{audience}"])
