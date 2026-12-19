"""PROPOSED recruitment-specific eligibility and freshness rules (MS2). Advisory only: nothing here writes
`sponsorship_signals.creator_eligibility`, and no matching, recommendation or digest code imports this module. The rules
exist so a later milestone (multi-signal ranking) can adopt, change or reject them with data from the MS2 experiment.

A recruitment signal is *proposed eligible* only when ALL hold:
  1. sponsorship-class signal about a RESOLVED brand identity (agency-led pages with undisclosed brands never qualify);
  2. availability is `active_campaign` with a deadline at least `MIN_DAYS_LEFT` away, or `evergreen` revalidated within
     `EVERGREEN_MAX_AGE_DAYS`; ambiguous / historical / expired / withdrawn never qualify;
  3. evidence quality >= moderate from an OFFICIAL first-party page (source type creator_recruitment_page|agency_page|
     affiliate_page) fetched by us; snippets/news copies cannot qualify on their own;
  4. a verbatim recruitment quote and an application URL are present (a reachable form alone proves nothing: 2 and 3 must
     also hold) and no contradicting evidence is linked;
  5. observed within `FRESH_MAX_AGE_DAYS`.
Compensation is a LABEL, not a gate: `paid`/`gifted` are explicit; `affiliate_commission`/`revenue_share` are commission
programs; `unspecified`/`unknown` say nothing about payment. Digest-worthy (proposal) = explicit paid or gifted AND an
active_campaign; evergreen programs and unspecified compensation are listed but never pushed."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

MIN_DAYS_LEFT = 3
EVERGREEN_MAX_AGE_DAYS = 14
FRESH_MAX_AGE_DAYS = 30
QUALITY_OK = ("moderate", "strong")
OFFICIAL_TYPES = ("creator_recruitment_page", "agency_page", "affiliate_page")
COMPENSATION_RANK = {"paid": 0, "gifted": 1, "revenue_share": 2, "affiliate_commission": 2, "unspecified": 3, "unknown": 4}


@dataclass(frozen=True)
class Proposal:
    eligible: bool
    digest_worthy: bool
    rank_hint: int               # lower = better; only meaningful among eligible findings
    reasons: tuple[str, ...]     # why not eligible (or the satisfied rules, when eligible)


def proposed_eligibility(sig, evidence_source_types: list[str], *, has_contradiction: bool, has_quote: bool, now: datetime) -> Proposal:
    why: list[str] = []
    if sig.is_synthetic:
        why.append("synthetic")
    if sig.signal_class != "sponsorship_signal":
        why.append("not_sponsorship_class")
    if sig.identity_status != "resolved" or sig.brand_id is None:
        why.append("brand_identity_not_resolved" + ("_agency_led" if "agency_led_brand_undisclosed" in (sig.reasons or []) else ""))
    avail = sig.availability
    if avail == "active_campaign":
        if sig.expires_at is None or sig.expires_at < now + timedelta(days=MIN_DAYS_LEFT):
            why.append("deadline_missing_or_too_close")
    elif avail == "evergreen":
        if sig.last_validated_at is None or sig.last_validated_at < now - timedelta(days=EVERGREEN_MAX_AGE_DAYS):
            why.append("evergreen_not_recently_revalidated")
    else:
        why.append(f"availability_{avail or 'unknown'}")
    if sig.evidence_quality not in QUALITY_OK:
        why.append("evidence_quality_below_moderate")
    if not any(t in OFFICIAL_TYPES for t in evidence_source_types):
        why.append("no_official_first_party_page")
    if not (sig.requirements or {}).get("application_url"):
        why.append("no_application_url")
    if not has_quote:
        why.append("no_verbatim_quote")
    if has_contradiction:
        why.append("contradicting_evidence")
    if sig.last_observed_at < now - timedelta(days=FRESH_MAX_AGE_DAYS):
        why.append("observation_too_old")
    if sig.lifecycle in ("expired", "withdrawn", "superseded"):
        why.append(f"lifecycle_{sig.lifecycle}")
    eligible = not why
    digest = eligible and avail == "active_campaign" and sig.compensation_type in ("paid", "gifted")
    return Proposal(eligible, digest, COMPENSATION_RANK.get(sig.compensation_type, 4),
                    tuple(why) if why else ("all_recruitment_rules_satisfied",))
