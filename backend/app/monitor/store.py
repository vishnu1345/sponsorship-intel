"""Transactional monitoring state, signal reconciliation and source withdrawal."""
from datetime import datetime, timedelta

from sqlalchemy import delete, func, select
from sqlalchemy.dialects.postgresql import insert

from app.evidence.service import EvidenceDraft, EvidenceLink, SignalDraft, ingest_evidence, record_signal, recompute_signal
from app.evidence.text import quote_in_text
from app.models import EvidenceRecord, MonitorChange, MonitorPage, SignalEvidence, SponsorshipSignal
from app.monitor.extract import SNAPSHOT_VERSION, change_set, priority, snapshot_fingerprint, stable
from app.monitor.policy import KEY, kind_for, monitor_url, url_key, verified_brands


def add_targets(s, brand, urls, settings, now, *, synthetic=False):
    count = s.scalar(select(func.count()).select_from(MonitorPage).where(MonitorPage.brand_id == brand.id,
                                                                        MonitorPage.is_synthetic == synthetic))
    for url in sorted(set(urls), key=lambda u: (priority(kind_for(u)), u)):
        if count >= settings.monitor_pages_per_domain:
            break
        url = monitor_url(url, brand.canonical_domain)
        kind = kind_for(url) if url else None
        if not kind or not settings.permits(url, brand.canonical_domain):
            continue
        inserted = s.execute(insert(MonitorPage).values(brand_id=brand.id, domain=brand.canonical_domain, url=url,
            url_key=url_key(url), kind=kind, is_synthetic=synthetic, next_due_at=now)
            .on_conflict_do_nothing(index_elements=["brand_id", "url_key", "is_synthetic"]).returning(MonitorPage.id)).scalar()
        count += int(inserted is not None)


def interval(page, settings):
    return timedelta(minutes=page.interval_minutes or 60 * (settings.monitor_partnership_hours if page.kind == "partnership" else settings.monitor_page_hours))


def topic_for(key, item):
    kind = item["kind"]
    if kind == "program":
        return item["signal_type"], "monitor:" + stable(key)[:32]
    if kind == "launch" and len(item["quote"]) >= 15:
        return "product_launch", "monitor:" + stable(key)[:32]
    if kind == "campaign":
        return "marketing_campaign", "monitor:" + stable(key)[:32]
    return None, None


def signals_for_page(s, page):
    if page.evidence_id is None:
        return []
    return list(s.scalars(select(SponsorshipSignal).join(SignalEvidence).where(
        SignalEvidence.evidence_id == page.evidence_id, SponsorshipSignal.topic_key.startswith("monitor:"))))


def unlink(s, signal, evidence_id, now):
    s.execute(delete(SignalEvidence).where(SignalEvidence.signal_id == signal.id, SignalEvidence.evidence_id == evidence_id))
    if not s.scalar(select(SignalEvidence.evidence_id).where(SignalEvidence.signal_id == signal.id).limit(1)):
        signal.lifecycle, signal.availability, signal.next_validation_at = "withdrawn", "withdrawn", None
        signal.verification_status = "unverified"
        signal.evidence_quality = "weak"
    else:
        recompute_signal(s, signal, now=now)


def withdraw(s, page, now):
    for signal in signals_for_page(s, page):
        unlink(s, signal, page.evidence_id, now)
    if page.evidence_id:
        ev = s.get(EvidenceRecord, page.evidence_id)
        if ev:
            ev.verification_status = "rejected"


def remove_page(s, page, now):
    withdraw(s, page, now)
    evidence = s.get(EvidenceRecord, page.evidence_id) if page.evidence_id else None
    s.delete(page)
    s.flush()
    if evidence and evidence.adapter_key == KEY:
        s.delete(evidence)
    s.flush()


def maintenance(s, settings, now):
    brands = verified_brands(s, settings)
    pages = s.scalars(select(MonitorPage).where(~MonitorPage.is_synthetic).with_for_update()).all()
    retained = {}
    for page in pages:
        brand = brands.get(page.domain)
        if not brand or brand.id != page.brand_id or not settings.permits(page.url, page.domain):
            remove_page(s, page, now)
        else:
            retained.setdefault(page.domain, []).append(page)
    # Trim only never-observed targets if a cap was lowered. Preserve existing public observations.
    for domain_pages in retained.values():
        observed = [p for p in domain_pages if p.last_success_at is not None]
        pending = sorted((p for p in domain_pages if p.last_success_at is None), key=lambda p: (priority(p.kind), p.next_due_at, p.url_key))
        for p in pending[max(0, settings.monitor_pages_per_domain - len(observed)):]:
            remove_page(s, p, now)
    for signal in s.scalars(select(SponsorshipSignal).where(SponsorshipSignal.topic_key.startswith("monitor:"),
            ~SponsorshipSignal.is_synthetic, SponsorshipSignal.lifecycle.in_(("active", "observed")),
            SponsorshipSignal.expires_at <= now)):
        signal.lifecycle = "expired"
        if signal.availability:
            signal.availability = "expired"


def evidence_text(snapshot):
    # Entries are sorted, short and source-grounded. No raw HTML or unbounded product descriptions.
    lines = [snapshot["title"] or "Public website observation"]
    for item in snapshot["items"].values():
        lines.append(item["quote"])
        lines.extend(item.get("requirements", []))
        if item.get("sku"):
            lines.append(item["sku"])
        lines.append(item["url"])
    return "\n".join(lines)[:20000]


def record_snapshot(s, page, brand, snapshot, settings, now, metrics, interpret=None):
    """A valid first fetch is a baseline; later normalized item changes are inspectable and may support signals."""
    previous = page.snapshot
    # Links and canonical URL are discovery metadata; ordering and tracking parameters are not content changes.
    snapshot = {k: snapshot[k] for k in ("title", "items", "complete")}
    snapshot["version"] = SNAPSHOT_VERSION
    fp = snapshot_fingerprint(snapshot["items"])
    old_seen = page.last_success_at
    baseline = not previous or page.status == "gone" or previous.get("version") != SNAPSHOT_VERSION
    changes = [] if baseline else change_set(previous, snapshot)
    metrics["baselines" if baseline else "changed_pages" if changes else "stable_pages"] += 1
    if previous and previous.get("version") != SNAPSHOT_VERSION:
        metrics["extractor_rebaselines"] += 1
    result = ingest_evidence(s, EvidenceDraft("brand_website", KEY, evidence_text(snapshot), title=snapshot["title"],
        canonical_url=page.final_url or page.url, external_id=f"monitor:{page.id}", observed_at=now,
        is_synthetic=page.is_synthetic, provenance={"access": "official_public_page", "brand_id": str(brand.id),
        "previous_observation": old_seen.isoformat() if old_seen else None}), now=now)
    page.evidence_id = result.evidence.id
    if page.status == "gone" and result.evidence.verification_status == "rejected":
        result.evidence.verification_status = "unverified"
    evidence_allowed = result.evidence.verification_status in ("unverified", "verified")
    metrics["evidence_" + {"created": "created", "observed_again": "seen_again", "revised": "revised"}[result.outcome]] += 1
    if baseline or changes:
        page.previous_snapshot, page.previous_observed_at = previous, old_seen
    page.snapshot, page.fingerprint = snapshot, fp
    current_topics = {topic: item for key, item in snapshot["items"].items() if (topic := topic_for(key, item)[1])}
    existing = {sig.topic_key: sig for sig in signals_for_page(s, page)}
    for topic, sig in existing.items():
        item = current_topics.get(topic)
        if not evidence_allowed or not item or not quote_in_text(item["quote"], result.evidence.observed_text) or item.get("availability") in ("expired", "withdrawn", "historical"):
            unlink(s, sig, result.evidence.id, now)
    for action, key, before, after in changes:
        topic = None
        if after:
            signal_type, topic = topic_for(key, after)
            if evidence_allowed and signal_type and after.get("availability") not in ("expired", "withdrawn", "historical") and quote_in_text(after["quote"], result.evidence.observed_text):
                # Campaign mentions with no announcement cue require a positive optional interpretation.
                if signal_type == "marketing_campaign" and not any(v in after["quote"].casefold() for v in ("launch", "announce", "introduc", "unveil", "partner")):
                    if not interpret or not interpret(after["quote"]):
                        signal_type = None
                if signal_type:
                    expiry = datetime.fromisoformat(after["deadline"]) if after.get("deadline") else now + timedelta(days=60)
                    sig = record_signal(s, SignalDraft(signal_type, brand.name, [EvidenceLink(result.evidence.id, "primary", after["quote"])],
                        brand_id=brand.id, identity_basis=("verified_official_domain",), subject_domain=page.domain,
                        topic_key=topic, compensation_type="unknown", expires_at=expiry,
                        requirements=after.get("requirement_values", {}),
                        requirements_quote=" || ".join(after.get("requirements", [])),
                        reasons=("website_change_observed",), is_synthetic=page.is_synthetic), now=now)
                    if after.get("kind") == "program":
                        # MS1 merges requirements; replace the old terms on a new explicit MS5 observation.
                        allowed = set(after.get("requirement_values", {}))
                        sig.requirements = {k: v for k, v in sig.requirements.items() if k in allowed | {"_quote"}} if allowed and all(quote_in_text(q, result.evidence.observed_text) for q in after.get("requirements", [])) else {}
                    sig.availability = after.get("availability")
                    sig.lifecycle = "observed" if sig.availability == "ambiguous" or sig.availability is None else "active"
                    sig.expires_at = expiry
                    sig.last_validated_at, sig.next_validation_at = now, now + interval(page, settings)
                    sig.creator_eligibility, sig.eligibility_policy_version = "not_evaluated", None
                    metrics["signals_recorded"] += 1
                else:
                    topic = None
            else:
                topic = None
        s.add(MonitorChange(page_id=page.id, is_synthetic=page.is_synthetic, action=action, item_key=key,
                            before=before, after=after, previous_observed_at=old_seen, observed_at=now, signal_topic=topic))
        metrics["changes_" + action] += 1
    # Revalidate unchanged support without reviving expired/withdrawn claims or changing their observation dates.
    for topic, sig in existing.items():
        if evidence_allowed and topic in current_topics and sig.lifecycle in ("observed", "active"):
            sig.last_validated_at, sig.next_validation_at = now, now + interval(page, settings)
            item = current_topics[topic]
            if item["kind"] == "program" and not item.get("deadline"):
                sig.expires_at = now + timedelta(days=60)
    s.flush()
    trim_history(s, page)


def trim_history(s, page):
    keep = select(MonitorChange.id).where(MonitorChange.page_id == page.id).order_by(
        MonitorChange.observed_at.desc(), MonitorChange.id.desc()).limit(300)
    s.execute(delete(MonitorChange).where(MonitorChange.page_id == page.id, MonitorChange.id.not_in(keep)))
