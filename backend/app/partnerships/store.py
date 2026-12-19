"""Revision-scoped program terms and historical relationships using shared MS1 evidence."""
from collections import Counter
from datetime import datetime, timedelta
from hashlib import sha256

from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert

from app.evidence.relationships import get_or_create_creator, record_relationship
from app.evidence.resolution import resolve_brand
from app.evidence.service import EvidenceLink, SignalDraft, record_signal, recompute_signal
from app.evidence.text import comparison_text, quote_in_text
from app.models import BrandCreatorRelationship, EvidenceRecord, PartnershipObservation, RelationshipEvidence, SignalEvidence, SponsorshipSignal
from app.partnerships.policy import KEY, host_for, page_key
from app.reverse.ingest import repair_relationship

SHARED_MODEL = {"affiliate_commission": "affiliate_commission", "barter": "barter", "gifted": "gifted",
                "fixed_fee": "paid", "unspecified": "unspecified"}


def digest(value):
    return sha256(value.encode()).hexdigest()[:32]


def program_name(item):
    title = item["title"].split("|")[0].strip()
    name = comparison_text(title)
    brand = comparison_text(item.get("brand") or "")
    name = name.removeprefix("join the ").removeprefix("join our ")
    if brand:
        name = name.removeprefix(brand + " ").removesuffix(" " + brand)
    return name.replace("programme", "program") or item["program_type"]


def resolve(s, ev, item, grant):
    if not item["brand"]:
        return None, None
    domain = ev.publisher_key if grant.kind == "brand" else None
    resolution = resolve_brand(s, item["brand"], domain=domain)
    return resolution, domain


def canonical_topic(s, ev, item, grant, resolution):
    if item["kind"] == "case":
        creator = item.get("creator") or {}
        # A reported case and each explicit public platform identity are separate observations.
        return "ms6:" + digest(f"case:{page_key(ev.canonical_url)}:{comparison_text(item['brand'] or '')}:{creator.get('platform')}:{creator.get('handle')}")
    normalized = program_name(item)
    application = page_key(item["application_url"]) if item.get("application_url") else None
    q = (select(PartnershipObservation, SponsorshipSignal, EvidenceRecord).join(SponsorshipSignal,
          SponsorshipSignal.id == PartnershipObservation.signal_id).join(EvidenceRecord, EvidenceRecord.id == PartnershipObservation.evidence_id)
         .where(PartnershipObservation.kind == "program", PartnershipObservation.program_type == item["program_type"],
                SponsorshipSignal.signal_type == item["signal_type"], SponsorshipSignal.is_synthetic == ev.is_synthetic,
                SponsorshipSignal.topic_key.startswith("ms6:"), SponsorshipSignal.lifecycle != "superseded"))
    if resolution and resolution.brand_id:
        q = q.where(SponsorshipSignal.brand_id == resolution.brand_id)
    else:
        # Do not merge unverified brand spellings across independent publishers without the same application URL.
        q = q.where(SponsorshipSignal.brand_id.is_(None), PartnershipObservation.brand_name == item.get("brand"))
    for observation, sig, evidence in s.execute(q.order_by(SponsorshipSignal.created_at).limit(100).execution_options(populate_existing=True)):
        if not item["brand"] and evidence.publisher_key != ev.publisher_key:
            continue
        other_app = page_key(observation.application_url) if observation.application_url else None
        if application and other_app == application:
            return sig.topic_key
        same_identity = bool(resolution and resolution.brand_id) or evidence.publisher_key == ev.publisher_key
        if same_identity and observation.program_name == normalized and (not application or not other_app or application == other_app or normalized in ("affiliate program", "ambassador program", "referral program")):
            return sig.topic_key
    seed = f"program:{item['program_type']}:{normalized}:{application or ev.publisher_key}"
    return "ms6:" + digest(seed)


def valid_rows(s, signal, now):
    result = s.execute(select(PartnershipObservation, EvidenceRecord, SignalEvidence).join(EvidenceRecord,
        EvidenceRecord.id == PartnershipObservation.evidence_id).join(SignalEvidence,
        (SignalEvidence.signal_id == PartnershipObservation.signal_id) & (SignalEvidence.evidence_id == EvidenceRecord.id))
        .where(PartnershipObservation.signal_id == signal.id, EvidenceRecord.adapter_key == KEY,
            EvidenceRecord.revision == PartnershipObservation.revision, EvidenceRecord.is_synthetic == signal.is_synthetic,
            EvidenceRecord.verification_status.in_(("verified", "unverified"))).execution_options(populate_existing=True))
    return [(row, ev) for row, ev, link in result if quote_in_text(link.quote, ev.observed_text)]


def refresh_signal(s, sig, now):
    rows = valid_rows(s, sig, now)
    if not rows:
        sig.lifecycle, sig.availability, sig.next_validation_at = "withdrawn", "withdrawn", None
        sig.expires_at = None
        sig.compensation_type, sig.compensation_basis, sig.requirements = "unknown", None, {}
        sig.verification_status, sig.evidence_quality = "unverified", "weak"
        return
    availability = set()
    deadlines = []
    for row, ev in rows:
        deadline = datetime.fromisoformat(row.details["deadline"]) if row.details.get("deadline") else None
        value = "expired" if deadline and deadline <= now and row.availability != "historical" else row.availability
        availability.add(value)
        if deadline and deadline > now:
            deadlines.append(deadline)
    sig.availability = next(iter(availability)) if len(availability) == 1 else "ambiguous"
    sig.expires_at = min(deadlines) if deadlines and sig.availability == "active_campaign" else None
    if sig.availability == "expired":
        sig.lifecycle = "expired"
    elif sig.availability in ("active_campaign", "evergreen"):
        sig.lifecycle = "active"
    else:
        sig.lifecycle = "observed"
    models = {r.compensation_model for r, _ in rows}
    example = rows[0][0]
    model = next(iter(models)) if len(models) == 1 else "unknown"
    sig.compensation_type = SHARED_MODEL.get(model, "unknown")
    sig.compensation_basis = None
    if sig.compensation_type == "paid":
        if sig.brand_id and sig.signal_class == "sponsorship_signal" and all(r.publisher_kind == "brand" and any(
            t["kind"] == "fixed_fee" and quote_in_text(t["quote"], ev.observed_text) for t in r.details.get("terms", [])) for r, ev in rows):
            sig.compensation_basis = "explicit_statement"
        else:
            sig.compensation_type = "unknown"
    terms_sets = {tuple(sorted({(t["kind"], tuple(t["rates"]), tuple(t["amounts"])) for t in r.details.get("terms", [])})) for r, _ in rows}
    sig.reasons = sorted((set(sig.reasons) - {"ms6_conflicting_terms"}) | ({"ms6_conflicting_terms"} if len(models) > 1 or len(terms_sets) > 1 else set()))
    values = example.details.get("requirements", {})
    # Source-specific values are authoritative; the shared field is only populated when all reports agree.
    if all(r.details.get("requirements", {}) == values for r, _ in rows):
        from app.evidence.service import _valid_requirements
        quotes = example.details.get("requirement_quotes", [])
        sig.requirements = {**_valid_requirements(values), "_quote": " || ".join(quotes)[:900]} if values and quotes else {}
    else:
        sig.requirements = {}
    sig.last_validated_at = max(ev.last_observed_at for _, ev in rows)
    due = [datetime.fromisoformat(ev.meta["partnership_next"]) for _, ev in rows if ev.meta.get("partnership_next")]
    sig.next_validation_at = min(due) if due else None
    sig.creator_eligibility, sig.eligibility_policy_version = "not_evaluated", None
    recompute_signal(s, sig, now=now)
    if sig.availability in ("historical", "ambiguous"):
        sig.lifecycle = "observed"
    s.flush()


def relation_for(s, ev, sig, item, previous, kept):
    identity = item.get("creator")
    if not sig.brand_id or not identity or item["kind"] != "case":
        return None
    try:
        creator = get_or_create_creator(s, identity["platform"], identity["handle"], is_synthetic=ev.is_synthetic, created_by_adapter=KEY)
    except ValueError:
        return None
    existing = s.scalar(select(BrandCreatorRelationship.id).join(RelationshipEvidence).where(
        BrandCreatorRelationship.brand_id == sig.brand_id, BrandCreatorRelationship.observed_creator_id == creator.id,
        BrandCreatorRelationship.relationship_type == identity["relationship"], RelationshipEvidence.evidence_id == ev.id))
    if existing and existing not in previous and existing not in kept:
        return None  # an observation already owned by a different adapter must survive MS6 cleanup
    rel = record_relationship(s, brand_id=sig.brand_id, creator=creator, relationship_type=identity["relationship"], evidence_id=ev.id)
    if rel.id in kept:
        return None
    kept.add(rel.id)
    return rel.id


def grounded(item, ev):
    if not quote_in_text(item["quote"], ev.observed_text) or (item.get("brand") and not quote_in_text(item.get("brand_quote"), ev.observed_text)):
        return False
    return all(quote_in_text(q, ev.observed_text) for q in [item.get("availability_quote"), item.get("deadline_quote"),
               item.get("application_quote"), *item.get("requirement_quotes", []), *[t["quote"] for t in item.get("terms", [])],
               *[n["quote"] for n in item.get("named_creators", [])]] if q)


def reconcile(s, ev, grant, findings, settings, now):
    previous = list(s.scalars(select(PartnershipObservation).where(PartnershipObservation.evidence_id == ev.id)))
    previous_rids = {row.relationship_id for row in previous if row.relationship_id}
    previous_sigs = {row.signal_id for row in previous}
    kept, kept_rids, counts = set(), set(), Counter()
    if ev.verification_status not in ("unverified", "verified"):
        findings = []
    for item in findings:
        if not grounded(item, ev):
            counts["ungrounded"] += 1
            continue
        res, domain = resolve(s, ev, item, grant)
        if grant.kind == "brand" and res and res.brand_id and "domain_match" in res.basis and "name_match" not in res.basis:
            counts["identity_domain_conflict"] += 1
            continue
        if not item["brand"]:
            domain = ev.publisher_key
        topic = canonical_topic(s, ev, item, grant, res)
        reasons = ["ms6_public_observation"]
        if not item["brand"]:
            reasons.append("agency_publisher_is_not_campaign_brand")
        sig = record_signal(s, SignalDraft(item["signal_type"], item["brand"] or grant.name,
            [EvidenceLink(ev.id, "primary", item["quote"])], subject_domain=domain, topic_key=topic,
            compensation_type="unknown", reasons=tuple(reasons), is_synthetic=ev.is_synthetic), now=now)
        if sig.id in kept:
            continue
        kept.add(sig.id)
        if not sig.brand_id:
            counts["identity_review"] += 1
        rid = relation_for(s, ev, sig, item, previous_rids, kept_rids)
        values = {"revision": ev.revision, "kind": item["kind"], "publisher_kind": grant.kind, "publisher_name": grant.name,
                  "program_type": item["program_type"], "program_name": program_name(item), "brand_name": item["brand"],
                  "application_url": item.get("application_url"), "availability": item["availability"],
                  "compensation_model": item["model"], "details": item, "relationship_id": rid}
        s.execute(insert(PartnershipObservation).values(evidence_id=ev.id, signal_id=sig.id, **values)
            .on_conflict_do_update(index_elements=["evidence_id", "signal_id"], set_=values))
        counts["programs" if item["kind"] == "program" else "historical_cases"] += 1
        counts["relationships"] += int(rid is not None)
    for rid in previous_rids - kept_rids:
        s.execute(delete(RelationshipEvidence).where(RelationshipEvidence.relationship_id == rid, RelationshipEvidence.evidence_id == ev.id))
        repair_relationship(s, rid)
    for sid in previous_sigs - kept:
        s.execute(delete(SignalEvidence).where(SignalEvidence.signal_id == sid, SignalEvidence.evidence_id == ev.id))
    s.flush()
    for sid in previous_sigs | kept:
        sig = s.get(SponsorshipSignal, sid)
        if sig:
            refresh_signal(s, sig, now)
    return counts


def withdraw_page(s, ev, now, *, remove=False):
    rows = list(s.scalars(select(PartnershipObservation).where(PartnershipObservation.evidence_id == ev.id)))
    ids = {r.signal_id for r in rows}
    for rid in {r.relationship_id for r in rows if r.relationship_id}:
        s.execute(delete(RelationshipEvidence).where(RelationshipEvidence.relationship_id == rid, RelationshipEvidence.evidence_id == ev.id))
        repair_relationship(s, rid)
    s.execute(delete(SignalEvidence).where(SignalEvidence.evidence_id == ev.id, SignalEvidence.signal_id.in_(ids)))
    if remove:
        s.delete(ev)
    s.flush()
    for sid in ids:
        sig = s.get(SponsorshipSignal, sid)
        if sig:
            refresh_signal(s, sig, now)


def maintenance(s, settings, now):
    rows = s.scalars(select(EvidenceRecord).where(EvidenceRecord.adapter_key == KEY, ~EvidenceRecord.is_synthetic)
        .order_by(EvidenceRecord.last_observed_at).limit(1000).with_for_update()).all()
    for ev in rows:
        grant = settings.grant(ev.canonical_url)
        if not grant or ev.provenance.get("publisher_kind") != grant.kind or ev.provenance.get("publisher_name") != grant.name or ev.last_observed_at <= now - timedelta(days=90):
            withdraw_page(s, ev, now, remove=True)
        elif ev.verification_status in ("disputed", "rejected"):
            withdraw_page(s, ev, now)
    # Dates belong to individual observations. Reaggregate when a deadline becomes past.
    sigs = s.scalars(select(SponsorshipSignal).where(SponsorshipSignal.topic_key.startswith("ms6:"), ~SponsorshipSignal.is_synthetic,
        SponsorshipSignal.lifecycle.in_(("active", "observed")), SponsorshipSignal.expires_at <= now).limit(300)).all()
    for sig in sigs:
        refresh_signal(s, sig, now)
