"""Cross-source deduplication and independent corroboration (MS1).

Two pieces of evidence are INDEPENDENT only if neither copies the other and they come from different publishers:

  * identical content fingerprint, or a simhash within `evidence_near_duplicate_distance` bits, marks a copy
    (syndication, reposts): `origin_evidence_id` points at the earliest evidence, so copies share one origin;
  * evidence from the same publisher (same domain / source key) counts once, however many pages it has;
  * a repeated observation of the same item is the same evidence row (observation_count), never a second one;
  * contradicting, rejected and disputed evidence never corroborates.

`independent_groups` is a union-find over those relations; the number of groups is the number of independent
sources. Limits (heuristics, not proofs): rewritten copies of one press release are not detected unless a
`derived_from` link is supplied, and near-duplicate lookup scans a bounded recent window.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.evidence.taxonomy import FIRST_PARTY_SOURCE_TYPES
from app.models import EvidenceRecord, SignalEvidence

NEAR_WINDOW_DAYS = 90
NEAR_SCAN_LIMIT = 5000
COUNTING_STATUSES = ("unverified", "verified")


def find_origin(s: Session, *, fingerprint: str, near: int | None, max_distance: int, exclude_identity: tuple[str, str],
                now: datetime, is_synthetic: bool = False) -> uuid.UUID | None:
    """Root evidence this one copies, if any (exact fingerprint first, then bounded near-duplicate scan)."""
    row = s.execute(text("""
        SELECT COALESCE(origin_evidence_id, id) FROM evidence_records
        WHERE content_fingerprint = :f AND is_synthetic = :syn AND NOT (source_type = :st AND identity_key = :ik)
        ORDER BY COALESCE(published_at, observed_at), created_at LIMIT 1
    """), {"f": fingerprint, "syn": is_synthetic, "st": exclude_identity[0], "ik": exclude_identity[1]}).first()
    if row:
        return row[0]
    if near is None or max_distance <= 0:
        return None
    row = s.execute(text("""
        SELECT COALESCE(origin_evidence_id, id) FROM (
            SELECT id, origin_evidence_id, near_fingerprint, published_at, observed_at FROM evidence_records
            WHERE is_synthetic = :syn AND near_fingerprint IS NOT NULL AND observed_at >= :since
              AND NOT (source_type = :st AND identity_key = :ik)
            ORDER BY observed_at DESC LIMIT :lim) recent
        WHERE bit_count(((recent.near_fingerprint # :n)::bit(64))) <= :d
        ORDER BY COALESCE(published_at, observed_at) LIMIT 1
    """), {"syn": is_synthetic, "since": now - timedelta(days=NEAR_WINDOW_DAYS), "lim": NEAR_SCAN_LIMIT, "n": near, "d": max_distance,
           "st": exclude_identity[0], "ik": exclude_identity[1]}).first()
    return row[0] if row else None


@dataclass(frozen=True)
class EvidenceGroup:
    evidence_ids: tuple[uuid.UUID, ...]
    publishers: tuple[str, ...]


def counting_evidence(s: Session, signal_id: uuid.UUID) -> list[tuple[EvidenceRecord, SignalEvidence]]:
    rows = s.execute(
        select(EvidenceRecord, SignalEvidence)
        .join(SignalEvidence, SignalEvidence.evidence_id == EvidenceRecord.id)
        .where(SignalEvidence.signal_id == signal_id, SignalEvidence.role != "contradicting",
               EvidenceRecord.verification_status.in_(COUNTING_STATUSES))
        .order_by(EvidenceRecord.created_at, EvidenceRecord.id)).all()
    return [(e, link) for e, link in rows]


def independent_groups(evidence: list[EvidenceRecord]) -> list[EvidenceGroup]:
    parent: dict[uuid.UUID, uuid.UUID] = {e.id: e.id for e in evidence}

    def find(x: uuid.UUID) -> uuid.UUID:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(a: uuid.UUID, b: uuid.UUID) -> None:
        parent[find(a)] = find(b)

    by_root: dict[uuid.UUID, uuid.UUID] = {}
    by_publisher: dict[str, uuid.UUID] = {}
    for e in evidence:
        root = e.origin_evidence_id or e.id
        for table, key in ((by_root, root), (by_publisher, e.publisher_key)):
            if key in table:
                union(e.id, table[key])  # type: ignore[index]
            else:
                table[key] = e.id  # type: ignore[index]
        # an evidence row that IS another's origin shares that origin's group
        if e.id in by_root and by_root[e.id] != e.id:
            union(e.id, by_root[e.id])
    groups: dict[uuid.UUID, list[EvidenceRecord]] = {}
    for e in evidence:
        groups.setdefault(find(e.id), []).append(e)
    return [EvidenceGroup(tuple(x.id for x in g), tuple(sorted({x.publisher_key for x in g}))) for g in groups.values()]


def grade_evidence(e: EvidenceRecord, has_quote: bool) -> str:
    """strong >= 3 points: first-party/structured source, known publication date, verbatim quote, verified status."""
    points = (e.source_type in FIRST_PARTY_SOURCE_TYPES or e.source_type == "ad_library") + (e.published_at is not None) \
        + bool(has_quote) + (e.verification_status == "verified")
    return "strong" if points >= 3 else "moderate" if points == 2 else "weak"


_RANK = {"weak": 0, "moderate": 1, "strong": 2}
_BY_RANK = ("weak", "moderate", "strong")


def best_quality(grades: list[str], independent: int, identity_resolved: bool) -> str:
    """Best single grade, one step up when independently corroborated, capped at weak for unresolved identities."""
    if not grades:
        return "weak"
    rank = max(_RANK[g] for g in grades)
    if independent >= 2:
        rank = min(rank + 1, 2)
    if not identity_resolved:
        rank = 0
    return _BY_RANK[rank]
