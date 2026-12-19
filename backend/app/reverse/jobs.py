from collections import Counter
from datetime import UTC, datetime

from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert

from app.models import EvidenceRecord, PipelineState, SignalEvidence, Source, SponsorshipSignal
from app.reverse.ingest import reconcile
from app.reverse.policy import KEY, MAX_AGE, RECHECK


def reserve_search(s, now, cap=16):
    """Reserve each upstream search before I/O. Failed attempts count; no query text is retained."""
    key = "reverse_search_daily"
    s.execute(insert(PipelineState).values(key=key).on_conflict_do_nothing())
    state = s.get(PipelineState, key, with_for_update=True)
    day = now.astimezone(UTC).date().isoformat()
    used = state.value.get("used", 0) if state.value.get("day") == day else 0
    if used >= cap:
        return False
    state.value = {"day": day, "used": used + 1}
    return True


def scan_news(s, settings, *, limit=50, now=None):
    now = now or datetime.now(UTC)
    hosts = [host for host, kind in settings.grants.items() if kind == "news"]
    stats = Counter()
    samples = []
    if not hosts:
        return {"inspected": 0, "reason": "no_granted_news_publishers"}
    key = "reverse_news"
    s.execute(insert(PipelineState).values(key=key).on_conflict_do_nothing())
    state = s.get(PipelineState, key, with_for_update=True)
    q = select(EvidenceRecord).where(EvidenceRecord.adapter_key == "news_rss", ~EvidenceRecord.is_synthetic,
                                     EvidenceRecord.publisher_key.in_(hosts)).order_by(EvidenceRecord.id)
    if state.value.get("last"):
        q = q.where(EvidenceRecord.id > state.value["last"])
    limit = max(1, min(100, limit))
    rows = s.scalars(q.limit(limit).with_for_update()).all()
    for ev in rows:
        try:
            with s.begin_nested():
                counts = reconcile(s, ev, settings, now)
            stats.update(counts)
            if len(samples) < 4 or counts["claims"]:
                samples.append({"url": ev.canonical_url, "claims": counts["claims"]})
        except Exception:
            stats["errors"] += 1
    state.value = {"last": str(rows[-1].id)} if len(rows) == limit else {}
    return {"inspected": len(rows), **stats, "sample": samples[:15]}


def remove_owned(s, ev):
    if ev.adapter_key != KEY:
        raise ValueError("only MS4 captures can be removed here")
    s.delete(ev)  # migration 0026 handles MS4 claim/link withdrawal atomically
    s.flush()


def prune(s, st, now):
    # Refresh and read eligibility have different deadlines. Physical removal runs even when discovery is disabled.
    from app.reverse.policy import KINDS
    from sqlalchemy import or_, tuple_
    pairs = [(host, KINDS[kind]) for host, kind in st.grants.items()]
    rows = s.scalars(select(EvidenceRecord).where(EvidenceRecord.adapter_key == KEY, ~EvidenceRecord.is_synthetic,
        or_(tuple_(EvidenceRecord.publisher_key, EvidenceRecord.source_type).not_in(pairs),
            EvidenceRecord.last_observed_at <= now - RECHECK, EvidenceRecord.published_at <= now - MAX_AGE,
            EvidenceRecord.verification_status.in_(["rejected", "disputed"])))
        .order_by(EvidenceRecord.last_observed_at).limit(100).with_for_update(skip_locked=True)).all()
    for ev in rows:
        remove_owned(s, ev)
    # News belongs to the RSS pipeline. Remove only MS4 derivatives on expiry or loss of permission.
    linked = select(SignalEvidence.evidence_id).join(SponsorshipSignal).where(
        SponsorshipSignal.topic_key.startswith("reverse:"))
    news_hosts = [host for host, kind in st.grants.items() if kind == "news"]
    articles = s.scalars(select(EvidenceRecord).where(EvidenceRecord.adapter_key == "news_rss",
        ~EvidenceRecord.is_synthetic, EvidenceRecord.id.in_(linked),
        or_(EvidenceRecord.publisher_key.not_in(news_hosts), EvidenceRecord.last_observed_at <= now - RECHECK,
            EvidenceRecord.published_at <= now - MAX_AGE, EvidenceRecord.origin_evidence_id.is_not(None),
            EvidenceRecord.provenance.has_key("ms4_copy"), EvidenceRecord.verification_status.in_(["disputed", "rejected"]),
            ~select(Source.id).where(Source.id == EvidenceRecord.source_id, Source.is_active).exists()))
        .limit(100).with_for_update(skip_locked=True)).all()
    for ev in articles:
        reconcile(s, ev, st, now)
    # Evidence deletion by its owning adapter may leave an empty MS4 signal.
    s.execute(delete(SponsorshipSignal).where(SponsorshipSignal.topic_key.startswith("reverse:"),
        ~select(SignalEvidence.signal_id).where(SignalEvidence.signal_id == SponsorshipSignal.id).exists()))
    return len(rows) + len(articles)
