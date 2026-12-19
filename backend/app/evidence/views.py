"""Read-side helpers for operators (CLI) and tests. Real data only unless `include_synthetic` is set: synthetic fixtures
never appear in operator summaries by default."""

from __future__ import annotations

from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session


def summary(s: Session, *, include_synthetic: bool = False) -> dict[str, Any]:
    flt = "" if include_synthetic else "WHERE NOT is_synthetic"
    one = lambda sql: s.execute(text(sql)).all()  # noqa: E731
    return {
        "evidence_by_source_type": dict(one(f"SELECT source_type, count(*) FROM evidence_records {flt} GROUP BY 1 ORDER BY 1")),
        "evidence_unknown_publication_date": one(f"SELECT count(*) FROM evidence_records {flt + (' AND' if flt else 'WHERE')} published_at IS NULL")[0][0],
        "evidence_copies": one(f"SELECT count(*) FROM evidence_records {flt + (' AND' if flt else 'WHERE')} origin_evidence_id IS NOT NULL")[0][0],
        "signals_by_class": dict(one(f"SELECT signal_class, count(*) FROM sponsorship_signals {flt} GROUP BY 1 ORDER BY 1")),
        "signals_by_identity": dict(one(f"SELECT identity_status, count(*) FROM sponsorship_signals {flt} GROUP BY 1 ORDER BY 1")),
        "signals_by_verification": dict(one(f"SELECT verification_status, count(*) FROM sponsorship_signals {flt} GROUP BY 1 ORDER BY 1")),
        "signals_creator_eligible": one(f"SELECT count(*) FROM sponsorship_signals {flt + (' AND' if flt else 'WHERE')} creator_eligibility = 'eligible'")[0][0],
        "mirror_cursor": s.execute(text("SELECT value FROM pipeline_state WHERE key = 'evidence_mirror'")).scalar(),
    }


def open_identities(s: Session, limit: int = 50) -> list[tuple]:
    """Ambiguous / unresolved identities awaiting investigation, most-supported first (real data only)."""
    return [tuple(r) for r in s.execute(text("""
        SELECT subject_name, subject_domain, identity_status, identity_basis->>0, count(*) AS signals,
               count(DISTINCT e.evidence_id) AS evidence
        FROM sponsorship_signals g LEFT JOIN signal_evidence e ON e.signal_id = g.id
        WHERE NOT g.is_synthetic AND g.identity_status <> 'resolved' AND g.lifecycle <> 'superseded'
        GROUP BY 1, 2, 3, 4 ORDER BY evidence DESC, 1 LIMIT :n"""), {"n": limit})]
