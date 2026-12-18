"""Read-only views of the signal pipeline for the admin API and the CLI (shared platform data only: lead counts are
aggregates, never creator identities)."""

from __future__ import annotations

import uuid
from datetime import date, datetime

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.signals.service import STATE_KEY

# Phase 15D: operational lead metrics count genuine creators only (synthetic/test accounts excluded)
GENUINE_LEAD = ("l.creator_id IN (SELECT cp.id FROM creator_profiles cp JOIN users u ON u.id = cp.user_id "
                "WHERE NOT u.is_synthetic)")


def _jsonable(d: dict) -> dict:
    out = {}
    for k, v in d.items():
        if isinstance(v, (datetime, date)):
            v = v.isoformat()
        elif isinstance(v, uuid.UUID):
            v = str(v)
        elif hasattr(v, "__float__") and not isinstance(v, (int, float, bool)):
            v = float(v)
        out[k] = v
    return out


def summary(s: Session) -> dict:
    last = s.execute(text("SELECT value, updated_at FROM pipeline_state WHERE key = :k"), {"k": STATE_KEY}).first()
    signals = s.execute(text("""
        SELECT COALESCE(signal_type, 'none') AS signal_type, strength, brand_role, count(*) AS n
        FROM article_signals WHERE classified_at IS NOT NULL GROUP BY 1, 2, 3 ORDER BY 4 DESC""")).mappings().all()
    by_type: dict = {}
    for r in signals:
        t = by_type.setdefault(r["signal_type"], {"total": 0, "responsible": 0, "by_strength": {}})
        t["total"] += r["n"]
        t["by_strength"][r["strength"]] = t["by_strength"].get(r["strength"], 0) + r["n"]
        if r["brand_role"] in ("primary", "co_primary"):
            t["responsible"] += r["n"]
    return {
        "pairs": s.execute(text("SELECT count(*) FROM article_signals")).scalar(),
        "classification_queue": s.execute(text("SELECT count(*) FROM article_signals WHERE needs_classification")).scalar(),
        "classification_errors": s.execute(text("SELECT count(*) FROM article_signals WHERE last_error IS NOT NULL")).scalar(),
        "signals_by_type": by_type,
        "brand_roles": dict(s.execute(text("SELECT brand_role, count(*) FROM article_signals "
                                           "WHERE classified_at IS NOT NULL GROUP BY 1")).all()),
        "methods": dict(s.execute(text("SELECT method, count(*) FROM article_signals WHERE signal_type IS NOT NULL "
                                       "GROUP BY 1")).all()),
        "events": {f"{st}/{src or 'unreviewed'}": n for st, src, n in s.execute(text(
            "SELECT status, review_source, count(*) FROM events GROUP BY 1, 2 ORDER BY 1, 2"))},
        "events_by_signal": [_jsonable(dict(r)) for r in s.execute(text("""
            SELECT COALESCE(signal_type, 'none') AS signal_type, status, count(*) AS n FROM events
            GROUP BY 1, 2 ORDER BY 1, 2""")).mappings()],
        "evaluation_queue": s.execute(text("SELECT count(*) FROM events WHERE needs_evaluation")).scalar(),
        "pending_reasons": dict(s.execute(text("""
            SELECT r, count(*) FROM events, jsonb_array_elements_text(COALESCE(decision_reasons, '[]')) r
            WHERE status = 'candidate' AND review_source = 'auto_policy' GROUP BY 1 ORDER BY 2 DESC""")).all()),
        "identity_conflicts": s.execute(text("""
            SELECT count(*) FROM events WHERE decision_reasons::text LIKE '%suspected_duplicate_brand%'""")).scalar(),
        "leads": dict(s.execute(text("""
            SELECT l.status, count(*) FROM leads l JOIN events e ON e.id = l.event_id
            WHERE e.review_source = 'auto_policy' AND {GENUINE_LEAD} GROUP BY 1""".format(GENUINE_LEAD=GENUINE_LEAD)
                                  )).all()),
        "last_cycle": {"at": last.updated_at.isoformat(), **last.value} if last else None,
    }


def list_events(s: Session, *, status: str | None, signal_type: str | None, review_source: str | None,
                q: str | None, limit: int, offset: int) -> tuple[list[dict], int]:
    params = {"st": status, "sig": signal_type, "src": review_source, "q": f"%{q.lower()}%" if q else None,
              "n": limit, "o": offset}
    where = ("WHERE (CAST(:st AS text) IS NULL OR e.status = :st) "
             "AND (CAST(:sig AS text) IS NULL OR e.signal_type = :sig) "
             "AND (CAST(:src AS text) IS NULL OR COALESCE(e.review_source, 'unreviewed') = :src) "
             "AND (CAST(:q AS text) IS NULL OR lower(b.name) LIKE :q OR lower(e.name) LIKE :q)")
    total = s.execute(text(f"SELECT count(*) FROM events e JOIN brands b ON b.id = e.brand_id {where}"),
                      params).scalar() or 0
    rows = s.execute(text(f"""
        SELECT e.id, b.name AS brand, b.verification_state AS brand_verification, e.name AS title, e.status,
               e.origin, e.review_source, e.signal_type, e.brand_role, e.classification_method, e.evidence_confidence,
               e.decision_reasons, e.explicit_open_call, e.event_date, e.expires_at, e.first_seen_at, e.last_seen_at,
               e.evaluated_at, e.policy_version, e.audience, e.marketing_relevance,
               (SELECT count(*) FROM event_articles ea WHERE ea.event_id = e.id) AS articles,
               (SELECT count(*) FROM leads l WHERE l.event_id = e.id AND {GENUINE_LEAD}) AS leads
        FROM events e JOIN brands b ON b.id = e.brand_id {where}
        ORDER BY e.last_seen_at DESC, e.id LIMIT :n OFFSET :o
    """), params).mappings().all()
    return [_jsonable(dict(r)) for r in rows], total


def event_detail(s: Session, event_id: uuid.UUID) -> dict | None:
    e = s.execute(text("""
        SELECT e.*, b.name AS brand, b.verification_state AS brand_verification, b.is_active AS brand_active
        FROM events e JOIN brands b ON b.id = e.brand_id WHERE e.id = :e"""), {"e": event_id}).mappings().first()
    if e is None:
        return None
    evidence = s.execute(text("""
        SELECT a.id AS article_id, a.title, a.url, src.name AS source, a.published_at, ea.is_representative,
               x.signal_type, x.signal_subtype, x.strength, x.brand_role, x.method, x.quote, x.quote_field,
               x.explicit_open_call, x.reasons, x.classified_at, x.last_error
        FROM event_articles ea JOIN articles a ON a.id = ea.article_id JOIN sources src ON src.id = a.source_id
        LEFT JOIN article_signals x ON x.article_id = ea.article_id AND x.brand_id = ea.brand_id
        WHERE ea.event_id = :e ORDER BY a.published_at NULLS LAST, a.id"""), {"e": event_id}).mappings().all()
    decisions = s.execute(text("""
        SELECT created_at, previous_status, status, signal_type, evidence_confidence, reasons, policy_version, actor
        FROM event_decisions WHERE event_id = :e ORDER BY created_at DESC LIMIT 50"""), {"e": event_id}).mappings().all()
    leads = dict(s.execute(text(f"SELECT l.status, count(*) FROM leads l WHERE l.event_id = :e AND {GENUINE_LEAD} "
                                "GROUP BY 1"),
                           {"e": event_id}).all())
    out = _jsonable({k: v for k, v in e.items() if k not in ("embedding_model", "embedding_model_revision")})
    return out | {"evidence": [_jsonable(dict(r)) for r in evidence],
                  "decisions": [_jsonable(dict(r)) for r in decisions], "leads": leads}


def list_signals(s: Session, *, signal_type: str | None, role: str | None, limit: int, offset: int) -> list[dict]:
    rows = s.execute(text("""
        SELECT b.name AS brand, a.title, src.name AS source, a.published_at, x.signal_type, x.signal_subtype,
               x.strength, x.brand_role, x.method, x.quote, x.reasons, x.last_error
        FROM article_signals x JOIN brands b ON b.id = x.brand_id JOIN articles a ON a.id = x.article_id
        JOIN sources src ON src.id = a.source_id
        WHERE (CAST(:t AS text) IS NULL OR COALESCE(x.signal_type, 'none') = :t)
          AND (CAST(:r AS text) IS NULL OR x.brand_role = :r)
        ORDER BY a.published_at DESC NULLS LAST, b.name LIMIT :n OFFSET :o
    """), {"t": signal_type, "r": role, "n": limit, "o": offset}).mappings().all()
    return [_jsonable(dict(r)) for r in rows]
