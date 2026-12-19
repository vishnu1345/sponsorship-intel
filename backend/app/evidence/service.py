"""Evidence ingestion and signal persistence (MS1). Source-independent: every adapter (and the legacy news mirror)
goes through `ingest_evidence` and `record_signal`. Idempotent: re-ingesting the same item or signal never duplicates.

Guarantees enforced here and again by CHECK constraints:
  * identity: a signal names a registry brand only when app.evidence.resolution says `resolved`;
  * compensation: `paid` is recorded only with an explicit basis, a verbatim supporting quote and non-weak evidence;
  * quotes and recruitment requirements are kept only when they occur verbatim in the linked evidence;
  * nothing here sets creator eligibility: new signals are `not_evaluated` and nothing reads them for creators.
"""

from __future__ import annotations

import hashlib
import logging
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.evidence import corroboration as corr
from app.evidence.config import EvidenceSettings, get_evidence_settings
from app.evidence.resolution import Resolution, domain_of, resolve_brand, subject_key_for
from app.evidence.taxonomy import (
    COMPENSATION_BASES,
    COMPENSATION_TYPES,
    EVIDENCE_ROLES,
    EVIDENCE_SOURCE_TYPES,
    EVIDENCE_VERIFICATION,
    PLATFORMS,
    REQUIREMENT_KEYS,
    SIGNAL_TAXONOMY,
    class_of,
)
from app.evidence.text import clean_observed_text, content_fingerprint, quote_in_text, simhash64
from app.models import Brand, EvidenceRecord, SignalEvidence, SponsorshipSignal
from app.normalization import normalize_url

logger = logging.getLogger("app.evidence")
POLICY_VERSION = "ms1-1"
SCRUB_KEYS = frozenset({"email", "phone", "contact", "contact_email", "address"})


def _now() -> datetime:
    return datetime.now(UTC)


# --- evidence -------------------------------------------------------------------------------------------------


@dataclass
class EvidenceDraft:
    source_type: str
    adapter_key: str
    observed_text: str
    title: str | None = None
    external_id: str | None = None
    canonical_url: str | None = None
    published_at: datetime | None = None          # the source's own date; None = unknown
    observed_at: datetime | None = None           # when we saw it (default: now)
    source_id: uuid.UUID | None = None
    publisher_key: str | None = None              # defaults to the URL's domain, else the adapter key
    language: str | None = None
    provenance: dict[str, Any] = field(default_factory=dict)
    meta: dict[str, Any] = field(default_factory=dict)
    verification_status: str = "unverified"
    is_synthetic: bool = False
    article_id: uuid.UUID | None = None
    derived_from: tuple[str, str] | None = None   # (source_type, identity_key) of the evidence this copies
    preserve_symbols: bool = False                # revision-sensitive compensation/currency evidence


@dataclass
class IngestResult:
    evidence: EvidenceRecord
    outcome: str                                  # created | observed_again | revised
    origin_evidence_id: uuid.UUID | None = None


def _clean_meta(meta: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in meta.items() if str(k).lower() not in SCRUB_KEYS}


def ingest_evidence(s: Session, d: EvidenceDraft, *, settings: EvidenceSettings | None = None,
                    now: datetime | None = None) -> IngestResult:
    settings = settings or get_evidence_settings()
    now = now or _now()
    if d.source_type not in EVIDENCE_SOURCE_TYPES:
        raise ValueError(f"unknown evidence source_type {d.source_type!r}")
    if d.verification_status not in EVIDENCE_VERIFICATION:
        raise ValueError(f"unknown verification_status {d.verification_status!r}")
    url = None
    if d.canonical_url:
        url = normalize_url(d.canonical_url)  # raises ValueError for unsafe/invalid URLs
    if not d.external_id and not url:
        raise ValueError("evidence needs an external_id or a canonical_url")
    identity = f"id:{d.external_id}" if d.external_id else f"url:{url}"
    text_ = clean_observed_text(d.observed_text)
    if not text_:
        raise ValueError("evidence has no observed text")
    title = clean_observed_text(d.title, 500) or None
    observed_at = d.observed_at or now
    if d.published_at and d.published_at.tzinfo is None:
        raise ValueError("published_at must be timezone-aware")
    publisher = (domain_of(url) if url else None) or d.publisher_key or d.adapter_key
    fingerprint = (hashlib.sha256(" ".join(f"{title or ''} {text_}".split()).encode()).hexdigest()
                   if d.preserve_symbols else content_fingerprint(title, text_))
    near = simhash64(f"{title or ''} {text_}")

    origin = None
    if d.derived_from:
        origin = s.scalar(select(EvidenceRecord.id).where(EvidenceRecord.source_type == d.derived_from[0],
                                                          EvidenceRecord.identity_key == d.derived_from[1],
                                                          EvidenceRecord.is_synthetic == d.is_synthetic))
        if origin:
            root = s.scalar(select(EvidenceRecord.origin_evidence_id).where(EvidenceRecord.id == origin))
            origin = root or origin
    if origin is None:
        origin = corr.find_origin(s, fingerprint=fingerprint, near=near, max_distance=settings.evidence_near_duplicate_distance,
                                  exclude_identity=(d.source_type, identity), now=now, is_synthetic=d.is_synthetic)

    values = {
        "id": uuid.uuid4(), "source_type": d.source_type, "source_id": d.source_id, "adapter_key": d.adapter_key,
        "external_id": d.external_id, "identity_key": identity, "canonical_url": url, "publisher_key": publisher,
        "title": title, "observed_text": text_, "language": d.language, "published_at": d.published_at,
        "observed_at": observed_at, "last_observed_at": observed_at, "content_fingerprint": fingerprint,
        "near_fingerprint": near, "origin_evidence_id": origin, "provenance": d.provenance,
        "verification_status": d.verification_status, "meta": _clean_meta(d.meta), "article_id": d.article_id,
        "is_synthetic": d.is_synthetic,
    }
    inserted = s.execute(insert(EvidenceRecord).values(**values).on_conflict_do_nothing().returning(EvidenceRecord.id)).scalar()
    if inserted:
        ev = s.get(EvidenceRecord, inserted)
        return IngestResult(ev, "created", origin)

    ev = s.scalar(select(EvidenceRecord).where(EvidenceRecord.source_type == d.source_type,
                                               EvidenceRecord.identity_key == identity).with_for_update())
    if ev is None:  # conflict was on article_id: another evidence row already mirrors this article
        ev = s.scalar(select(EvidenceRecord).where(EvidenceRecord.article_id == d.article_id))
        if ev is None:
            raise RuntimeError("evidence conflict could not be resolved")
        return IngestResult(ev, "observed_again", ev.origin_evidence_id)
    if ev.is_synthetic != d.is_synthetic:
        raise ValueError("an evidence identity cannot be both synthetic and real")
    ev.last_observed_at = max(ev.last_observed_at, observed_at)
    ev.observation_count += 1
    if fingerprint != ev.content_fingerprint:  # the source changed: keep one row, record the previous fingerprint
        history = list(ev.provenance.get("fingerprint_history", []))[-9:]
        history.append({"fingerprint": ev.content_fingerprint, "until": observed_at.isoformat()})
        ev.provenance = {**ev.provenance, **d.provenance, "fingerprint_history": history}
        ev.observed_text, ev.title, ev.content_fingerprint, ev.near_fingerprint = text_, title, fingerprint, near
        ev.revision += 1
        if d.published_at and ev.published_at is None:
            ev.published_at = d.published_at
        s.flush()
        return IngestResult(ev, "revised", ev.origin_evidence_id)
    if d.published_at and ev.published_at is None:
        ev.published_at = d.published_at  # a date learned later fills an unknown one, never replaces a known one
    s.flush()
    return IngestResult(ev, "observed_again", ev.origin_evidence_id)


# --- signals --------------------------------------------------------------------------------------------------


@dataclass
class EvidenceLink:
    evidence_id: uuid.UUID
    role: str = "supporting"
    quote: str | None = None


@dataclass
class SignalDraft:
    signal_type: str
    subject_name: str
    evidence: list[EvidenceLink]
    subject_domain: str | None = None
    country: str | None = None
    categories: tuple[str, ...] = ()
    brand_id: uuid.UUID | None = None             # pre-resolved by a trusted existing pipeline (legacy mirror)
    identity_basis: tuple[str, ...] = ()
    topic_key: str = ""
    platform: str | None = None
    compensation_type: str = "unknown"
    compensation_basis: str | None = None
    compensation_quote: str | None = None
    effective_at: datetime | None = None
    expires_at: datetime | None = None
    requirements: dict[str, Any] | None = None
    requirements_quote: str | None = None
    summary: str | None = None
    reasons: tuple[str, ...] = ()
    is_synthetic: bool = False


def _dedup_key(signal_type: str, subject_key: str, topic_key: str, synthetic: bool) -> str:
    raw = "|".join((signal_type, subject_key, topic_key, "syn" if synthetic else "real"))
    return hashlib.sha256(raw.encode()).hexdigest()


def _valid_requirements(req: dict[str, Any] | None) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for k, v in (req or {}).items():
        if k not in REQUIREMENT_KEYS:
            continue
        if k == "min_followers" and isinstance(v, int) and not isinstance(v, bool) and 0 <= v <= 1_000_000_000:
            out[k] = v
        elif k == "application_url":
            if isinstance(v, str) and v.startswith("https://") and len(v) <= 600 and not any(c.isspace() for c in v):
                out[k] = v
        elif k != "min_followers" and isinstance(v, list) and v and all(isinstance(i, str) and 0 < len(i) <= 80 for i in v):
            out[k] = v[:10]
    return out


def record_signal(s: Session, d: SignalDraft, *, settings: EvidenceSettings | None = None,
                  now: datetime | None = None) -> SponsorshipSignal:
    settings = settings or get_evidence_settings()
    now = now or _now()
    if d.signal_type not in SIGNAL_TAXONOMY:
        raise ValueError(f"unknown signal_type {d.signal_type!r}")
    if d.compensation_type not in COMPENSATION_TYPES:
        raise ValueError(f"unknown compensation_type {d.compensation_type!r}")
    if d.platform is not None and d.platform not in PLATFORMS:
        raise ValueError(f"unknown platform {d.platform!r}")
    if not d.evidence:
        raise ValueError("a signal needs at least one evidence link")
    for link in d.evidence:
        if link.role not in EVIDENCE_ROLES:
            raise ValueError(f"unknown evidence role {link.role!r}")
    ev_rows = {e.id: e for e in s.scalars(select(EvidenceRecord).where(EvidenceRecord.id.in_([x.evidence_id for x in d.evidence])))}
    if len(ev_rows) != len({x.evidence_id for x in d.evidence}):
        raise ValueError("unknown evidence id")
    if any(e.is_synthetic != d.is_synthetic for e in ev_rows.values()):
        raise ValueError("synthetic and real evidence cannot be mixed in one signal")

    reasons = list(d.reasons)
    domain = domain_of(d.subject_domain)
    if d.brand_id is not None:
        brand = s.get(Brand, d.brand_id)
        if brand is None or not brand.is_active or brand.merged_into_id is not None:
            raise ValueError("brand is unknown, inactive or merged")
        res = Resolution("resolved", brand.id, (brand.id,), tuple(d.identity_basis) or ("caller_resolved",),
                         subject_key_for(brand.name, None))
    elif "agency_publisher_is_not_campaign_brand" in reasons:
        res = Resolution("unresolved", basis=("agency_publisher_is_not_campaign_brand",),
                         subject_key=subject_key_for(d.subject_name, domain))
    else:
        res = resolve_brand(s, d.subject_name, domain=domain, country=d.country, categories=d.categories)
    subject_key = f"brand:{res.brand_id}" if res.status == "resolved" else res.subject_key
    key = _dedup_key(d.signal_type, subject_key, d.topic_key, d.is_synthetic)

    # quotes must be verbatim in their evidence; invalid ones are dropped, never repaired
    links: list[tuple[EvidenceLink, str | None]] = []
    for link in d.evidence:
        q = link.quote.strip() if link.quote else None
        if q and not quote_in_text(q, ev_rows[link.evidence_id].observed_text):
            reasons.append("quote_not_verbatim_dropped")
            q = None
        links.append((link, q[:600] if q else None))

    sig = s.scalar(select(SponsorshipSignal).where(SponsorshipSignal.dedup_key == key).with_for_update())
    first_obs = min(ev_rows[x.evidence_id].observed_at for x in d.evidence)
    last_obs = max(ev_rows[x.evidence_id].last_observed_at for x in d.evidence)
    if sig is None:
        sig = SponsorshipSignal(
            id=uuid.uuid4(), signal_type=d.signal_type, signal_class=class_of(d.signal_type), brand_id=res.brand_id,
            identity_status=res.status, identity_basis=list(res.basis),
            candidate_brand_ids=[str(b) for b in res.candidate_brand_ids] if res.status == "ambiguous" else [],
            subject_name=d.subject_name.strip()[:200], subject_domain=domain, subject_key=subject_key,
            topic_key=d.topic_key, dedup_key=key, platform=d.platform, first_observed_at=first_obs,
            last_observed_at=last_obs, freshness_at=last_obs, policy_version=POLICY_VERSION, is_synthetic=d.is_synthetic,
            reasons=[], summary=(d.summary or "")[:1000] or None)
        s.add(sig)
    else:
        sig.first_observed_at = min(sig.first_observed_at, first_obs)
        sig.last_observed_at = max(sig.last_observed_at, last_obs)
    if d.effective_at:
        sig.effective_at = d.effective_at
    if d.expires_at and (sig.expires_at is None or d.expires_at > sig.expires_at):
        sig.expires_at = d.expires_at
    if d.platform and not sig.platform:
        sig.platform = d.platform
    s.flush()

    for link, q in links:
        s.execute(insert(SignalEvidence).values(signal_id=sig.id, evidence_id=link.evidence_id, is_synthetic=d.is_synthetic,
                                                role=link.role, quote=q).on_conflict_do_update(
            index_elements=["signal_id", "evidence_id"], set_={"role": link.role, "quote": q})
            if q else insert(SignalEvidence).values(signal_id=sig.id, evidence_id=link.evidence_id,
                                                    is_synthetic=d.is_synthetic, role=link.role)
            .on_conflict_do_nothing(index_elements=["signal_id", "evidence_id"]))
    s.flush()

    # requirements only with a verbatim quote from the linked evidence
    req = _valid_requirements(d.requirements)
    if req:
        parts = [p.strip() for p in (d.requirements_quote or "").split(" || ") if p.strip()][:4]
        if parts and all(any(quote_in_text(p, e.observed_text) for e in ev_rows.values()) for p in parts):
            sig.requirements = {**sig.requirements, **req, "_quote": " || ".join(parts)[:900]}
        else:
            reasons.append("requirements_unsupported_dropped")

    if d.compensation_quote is not None and not any(
        quote_in_text(d.compensation_quote, evidence.observed_text) for evidence in ev_rows.values()
    ):
        reasons.append("compensation_quote_not_verbatim")
    else:
        _apply_compensation(sig, d, links, reasons)
    recompute_signal(s, sig, settings=settings, now=now)
    sig.reasons = sorted(set(sig.reasons) | set(reasons))
    s.flush()
    s.refresh(sig)
    return sig


def _apply_compensation(sig: SponsorshipSignal, d: SignalDraft, links: list[tuple[EvidenceLink, str | None]],
                        reasons: list[str]) -> None:
    ctype, basis = d.compensation_type, d.compensation_basis
    if basis is not None and basis not in COMPENSATION_BASES:
        basis = None
    if ctype == "paid":
        supported = basis is not None and any(q for _, q in links) and sig.signal_class == "sponsorship_signal"
        if not supported:
            reasons.append("paid_not_supported_downgraded")
            ctype, basis = "unknown", None
    if sig.compensation_type in ("unknown", "unspecified") or ctype == "paid":
        sig.compensation_type, sig.compensation_basis = ctype, basis if ctype == "paid" else sig.compensation_basis


def recompute_signal(s: Session, sig: SponsorshipSignal, *, settings: EvidenceSettings | None = None,
                     now: datetime | None = None) -> SponsorshipSignal:
    """Derived fields from the current evidence: quality, verification, freshness, lifecycle. Idempotent."""
    settings = settings or get_evidence_settings()
    now = now or _now()
    pairs = corr.counting_evidence(s, sig.id)
    groups = corr.independent_groups([e for e, _ in pairs])
    grades = [corr.grade_evidence(e, bool(link.quote)) for e, link in pairs]
    resolved = sig.identity_status == "resolved"
    sig.evidence_quality = corr.best_quality(grades, len(groups), resolved)

    contradicted = s.scalar(select(SignalEvidence.evidence_id).join(
        EvidenceRecord, EvidenceRecord.id == SignalEvidence.evidence_id).where(
        SignalEvidence.signal_id == sig.id, SignalEvidence.role == "contradicting",
        EvidenceRecord.verification_status.in_(corr.COUNTING_STATUSES)).limit(1)) is not None
    if sig.verification_status != "confirmed" or contradicted:
        sig.verification_status = ("disputed" if contradicted else "corroborated" if len(groups) >= 2
                                   else "single_source" if groups else "unverified")
    if sig.compensation_type == "paid" and sig.evidence_quality == "weak":
        sig.compensation_type, sig.compensation_basis = "unknown", None
        sig.reasons = sorted(set(sig.reasons) | {"paid_weak_evidence_downgraded"})

    dated = [e.published_at for e, _ in pairs if e.published_at]
    if dated:
        sig.freshness_at, sig.freshness_basis = max(dated), "published"
    else:
        seen = [e.last_observed_at for e, _ in pairs] or [sig.last_observed_at]
        sig.freshness_at, sig.freshness_basis = max(seen), "observed_only"

    if sig.lifecycle in ("observed", "active"):
        if sig.expires_at and sig.expires_at <= now:
            sig.lifecycle = "expired"
        elif (sig.lifecycle == "observed" and groups and sig.evidence_quality != "weak"
              and sig.availability in (None, "active_campaign", "evergreen")):  # MS2: ambiguous availability stays observed
            sig.lifecycle = "active"
    return sig


def freshness_band(sig: SponsorshipSignal, settings: EvidenceSettings | None = None, now: datetime | None = None) -> str:
    """fresh | recent | stale, from the best known date. observed_only signals are labelled so: we only know when we saw it."""
    settings = settings or get_evidence_settings()
    age = ((now or _now()) - sig.freshness_at).days
    band = "fresh" if age <= settings.evidence_fresh_days else "recent" if age <= settings.evidence_recent_days else "stale"
    return band if sig.freshness_basis == "published" else f"{band}_observed_only"


def confirm_signal(s: Session, signal_id: uuid.UUID, actor: str) -> SponsorshipSignal:
    """Explicit confirmation by a reviewer. Refused unless identity is resolved, the signal is a sponsorship signal and a
    VERIFIED evidence item carries a verbatim quote with strong evidence. Never called by ingestion."""
    sig = s.get(SponsorshipSignal, signal_id, with_for_update=True)
    if sig is None:
        raise ValueError("unknown signal")
    if sig.identity_status != "resolved" or sig.signal_class != "sponsorship_signal":
        raise ValueError("only resolved sponsorship signals can be confirmed")
    ok = any(e.verification_status == "verified" and link.quote and corr.grade_evidence(e, True) == "strong"
             for e, link in corr.counting_evidence(s, sig.id))
    if not ok:
        raise ValueError("confirmation needs verified, strong evidence with a verbatim quote")
    sig.verification_status = "confirmed"
    sig.reasons = sorted(set(sig.reasons) | {f"confirmed_by:{actor[:60]}"})
    s.flush()
    return sig


def refresh_lifecycles(s: Session, *, now: datetime | None = None, recruitment_synthetic: bool | None = None) -> int:
    """Expire signals whose explicit deadline passed. Returns the number changed."""
    res = s.execute(text("""UPDATE sponsorship_signals SET lifecycle = 'expired', updated_at = now(),
                                availability = CASE WHEN availability IN ('active_campaign', 'ambiguous') THEN 'expired'
                                                    ELSE availability END,
                                next_validation_at = CASE WHEN availability IS NOT NULL THEN NULL ELSE next_validation_at END
                            WHERE lifecycle IN ('observed', 'active') AND expires_at IS NOT NULL AND expires_at <= :n
                              AND (CAST(:synthetic AS boolean) IS NULL OR
                                   (availability IS NOT NULL AND is_synthetic = :synthetic))"""),
                    {"n": now or _now(), "synthetic": recruitment_synthetic})
    return res.rowcount or 0


def reresolve_open_signals(s: Session, *, limit: int = 100, settings: EvidenceSettings | None = None) -> dict[str, int]:
    """Retry identity resolution for ambiguous/unresolved signals (the registry may have grown). A newly resolved signal
    takes the resolved dedup key; if that key already exists its evidence is merged into it and the old row is marked
    `superseded`. Ambiguous/unresolved outcomes are left exactly as they were."""
    out = {"checked": 0, "resolved": 0, "merged": 0}
    # MS6 re-resolves on revision reconciliation so its source-specific and shared evidence links move together.
    rows = s.scalars(select(SponsorshipSignal).where(SponsorshipSignal.identity_status != "resolved",
                                                     SponsorshipSignal.lifecycle != "superseded",
                                                     ~SponsorshipSignal.topic_key.startswith("ms6:"))
                     .order_by(SponsorshipSignal.updated_at).limit(limit).with_for_update(skip_locked=True)).all()
    for sig in rows:
        if "agency_publisher_is_not_campaign_brand" in sig.reasons:
            continue
        out["checked"] += 1
        res = resolve_brand(s, sig.subject_name, domain=sig.subject_domain)
        if res.status != "resolved":
            continue
        new_key = _dedup_key(sig.signal_type, f"brand:{res.brand_id}", sig.topic_key, sig.is_synthetic)
        existing = s.scalar(select(SponsorshipSignal).where(SponsorshipSignal.dedup_key == new_key))
        if existing is None:
            sig.brand_id, sig.identity_status, sig.identity_basis = res.brand_id, "resolved", list(res.basis)
            sig.candidate_brand_ids, sig.subject_key, sig.dedup_key = [], f"brand:{res.brand_id}", new_key
            s.flush()
            recompute_signal(s, sig, settings=settings)
            out["resolved"] += 1
            continue
        s.execute(text("""INSERT INTO signal_evidence (signal_id, evidence_id, is_synthetic, role, quote, created_at)
                          SELECT :t, evidence_id, is_synthetic, role, quote, created_at FROM signal_evidence WHERE signal_id = :f
                          ON CONFLICT (signal_id, evidence_id) DO NOTHING"""), {"t": existing.id, "f": sig.id})
        sig.lifecycle, sig.dedup_key = "superseded", f"{sig.dedup_key}|superseded:{sig.id}"
        s.flush()
        existing.first_observed_at = min(existing.first_observed_at, sig.first_observed_at)
        existing.last_observed_at = max(existing.last_observed_at, sig.last_observed_at)
        recompute_signal(s, existing, settings=settings)
        out["merged"] += 1
    return out
