"""Read-only inspection queries for recruitment findings (CLI)."""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.recruitment.eligibility import proposed_eligibility
from app.models import SponsorshipSignal

TYPES = ("direct_creator_recruitment", "agency_recruitment", "ambassador_program", "affiliate_partnership")


def findings(s: Session, *, availability: str | None = None, limit: int = 50, include_synthetic: bool = False) -> list[dict]:
    rows = s.execute(text("""
        SELECT g.id, g.signal_type, g.subject_name, g.subject_domain, g.identity_status, g.availability, g.lifecycle,
               g.compensation_type, g.evidence_quality, g.expires_at, g.last_validated_at, g.requirements, g.summary,
               g.creator_eligibility, g.verification_status, g.candidate_brand_ids,
               (SELECT l.quote FROM signal_evidence l WHERE l.signal_id = g.id AND l.role = 'primary'
                 ORDER BY l.created_at LIMIT 1) AS quote,
               (SELECT e.canonical_url FROM signal_evidence l JOIN evidence_records e ON e.id = l.evidence_id
                 WHERE l.signal_id = g.id ORDER BY (l.role = 'primary') DESC, e.last_observed_at DESC LIMIT 1) AS url
        FROM sponsorship_signals g
        WHERE g.signal_type = ANY(:t) AND g.availability IS NOT NULL AND g.lifecycle <> 'superseded'
          AND (:syn OR NOT g.is_synthetic) AND (CAST(:a AS text) IS NULL OR g.availability = :a)
        ORDER BY g.last_observed_at DESC LIMIT :n"""),
        {"t": list(TYPES), "a": availability, "n": limit, "syn": include_synthetic}).mappings().all()
    return [dict(r) for r in rows]


def finding(s: Session, signal_id: str) -> dict | None:
    try:
        sig = s.get(SponsorshipSignal, UUID(signal_id))
    except ValueError:
        return None
    if sig is None or sig.is_synthetic or sig.availability is None:
        return None
    ev = s.execute(text("""
        SELECT e.id, e.source_type, e.canonical_url, e.title, e.published_at, e.last_observed_at, e.revision,
               e.provenance, e.meta, l.role, l.quote
        FROM signal_evidence l JOIN evidence_records e ON e.id = l.evidence_id WHERE l.signal_id = :i"""),
        {"i": signal_id}).mappings().all()
    prop = proposed_eligibility(sig, [e["source_type"] for e in ev], has_contradiction=any(e["role"] == "contradicting" for e in ev),
                                has_quote=any(e["quote"] for e in ev if e["role"] == "primary"),
                                now=datetime.now(UTC))
    return {"signal": {c: getattr(sig, c) for c in (
        "id", "signal_type", "subject_name", "subject_domain", "identity_status", "brand_id", "candidate_brand_ids", "compensation_type",
        "compensation_basis", "verification_status", "evidence_quality", "lifecycle", "availability", "expires_at",
        "last_validated_at", "next_validation_at", "validation_failures", "requirements", "summary", "reasons",
        "creator_eligibility")}, "evidence": [dict(e) for e in ev],
        "proposed_eligibility": {"eligible": prop.eligible, "digest_worthy": prop.digest_worthy, "reasons": list(prop.reasons)}}


def stats(s: Session, include_synthetic: bool = False) -> dict:
    q = lambda sql: [dict(r) for r in s.execute(text(sql), {"t": list(TYPES), "syn": include_synthetic}).mappings()]  # noqa: E731
    base = "FROM sponsorship_signals WHERE signal_type = ANY(:t) AND availability IS NOT NULL AND lifecycle <> 'superseded' AND (:syn OR NOT is_synthetic)"
    return {"by_type": q(f"SELECT signal_type, count(*) {base} GROUP BY 1 ORDER BY 1"),
            "by_availability": q(f"SELECT coalesce(availability,'-') availability, count(*) {base} GROUP BY 1 ORDER BY 1"),
            "by_compensation": q(f"SELECT compensation_type, count(*) {base} GROUP BY 1 ORDER BY 1"),
            "by_identity": q(f"SELECT identity_status, count(*) {base} GROUP BY 1 ORDER BY 1"),
            "unique_brands": q(f"SELECT count(DISTINCT subject_key) FILTER (WHERE lifecycle <> 'withdrawn' AND NOT reasons ? 'agency_publisher_is_not_campaign_brand') AS n {base}")[0]["n"]}
