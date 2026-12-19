"""Index only attributed, current observations. Never write to registered profiles or the brand registry."""
from collections import Counter
from hashlib import sha256

from sqlalchemy import delete, select, text
from sqlalchemy.dialects.postgresql import insert

from app.evidence.resolution import resolve_brand
from app.evidence.relationships import get_or_create_creator, record_relationship
from app.evidence.service import EvidenceLink, SignalDraft, record_signal
from app.models import BrandCreatorRelationship, RelationshipEvidence, ReverseAttribution, Source, SponsorshipSignal
from app.reverse.extract import claims
from app.reverse.policy import KEY, permitted


def reconcile(s, ev, settings, now):
    """Called under the evidence row/adapter lock. Preserve other adapters' links and claims."""
    prefix = f"reverse:{ev.id}:"
    previous = set(s.scalars(select(ReverseAttribution.relationship_id).where(ReverseAttribution.evidence_id == ev.id)))
    kept, signals, stats = set(), [], Counter()
    source_ok = (ev.adapter_key != "news_rss" or bool(s.scalar(select(Source.is_active).where(Source.id == ev.source_id))))
    approved = permitted(ev, settings, now) and source_ok
    portfolio = ev.publisher_key if settings.kind(ev.canonical_url) == "portfolio" else None
    found = claims(ev.observed_text, portfolio_host=portfolio) if approved else []
    for c in found:
        digest = sha256(c.quote.encode()).hexdigest()[:20]
        domain = ev.publisher_key if settings.kind(ev.canonical_url) == "brand" else None
        basis = resolve_brand(s, c.brand, domain=domain).basis if domain else ()
        if "domain_match" in basis and "name_match" not in basis:
            # An unrelated brand mentioned on an official site must not inherit the publisher identity.
            domain = None
        sig = record_signal(s, SignalDraft(signal_type=c.signal_type, subject_name=c.brand,
            subject_domain=domain,
            platform=c.platform, topic_key=prefix + digest, evidence=[EvidenceLink(ev.id, "primary", c.quote)],
            compensation_type=c.compensation, compensation_basis="explicit_statement" if c.compensation == "paid" else None,
            compensation_quote=c.quote, is_synthetic=ev.is_synthetic), now=now)
        sig.availability, sig.lifecycle = "historical", "observed"
        signals.append(sig.id)
        # A publisher's domain alone must not attribute a campaign featuring somebody else's brand.
        if not c.handle:
            stats["missing_platform_identity"] += 1
        if sig.brand_id is None:
            stats["identity_review"] += 1
        if not sig.brand_id or not c.handle or not c.platform:
            continue
        creator = get_or_create_creator(s, c.platform, c.handle, is_synthetic=ev.is_synthetic, created_by_adapter=KEY)
        existing = s.scalar(select(BrandCreatorRelationship.id).join(RelationshipEvidence).where(
            BrandCreatorRelationship.brand_id == sig.brand_id,
            BrandCreatorRelationship.observed_creator_id == creator.id,
            BrandCreatorRelationship.relationship_type == c.relationship,
            RelationshipEvidence.evidence_id == ev.id))
        if existing is not None and existing not in previous and existing not in kept:
            # MS4 must not acquire ownership of an existing MS1 observation.
            continue
        rel = record_relationship(s, brand_id=sig.brand_id, creator=creator, relationship_type=c.relationship,
            evidence_id=ev.id)  # compensation lives on the dated claim; never leak it across observations
        if rel.id in kept:  # the MS1 link represents one observation per document
            continue
        kept.add(rel.id)
        values = dict(signal_id=sig.id, revision=ev.revision, category=c.category, niche_slug=c.niche_slug,
                      audience_size=c.audience, country=c.country, campaign=c.campaign)
        s.execute(insert(ReverseAttribution).values(relationship_id=rel.id, evidence_id=ev.id, **values)
                  .on_conflict_do_update(index_elements=["relationship_id", "evidence_id"], set_=values))
    for rid in previous - kept:
        s.execute(delete(RelationshipEvidence).where(RelationshipEvidence.relationship_id == rid,
                                                     RelationshipEvidence.evidence_id == ev.id))
        repair_relationship(s, rid)
    s.execute(delete(SponsorshipSignal).where(SponsorshipSignal.topic_key.startswith(prefix),
                                              SponsorshipSignal.id.not_in(signals)))
    stats["attributed"] = len(kept)
    stats["claims"] = len(found)
    return stats


def repair_relationship(s, rid):
    rel = s.get(BrandCreatorRelationship, rid, with_for_update=True)
    counts = s.execute(text("""SELECT count(*), min(observed_at), max(observed_at)
                               FROM relationship_evidence WHERE relationship_id=:rid"""), {"rid": rid}).one()
    if rel:
        if counts[0]:
            rel.observation_count, rel.first_observed_at, rel.last_observed_at = counts
        else:
            s.delete(rel)
