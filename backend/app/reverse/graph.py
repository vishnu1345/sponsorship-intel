"""Read-time, evidence-scoped graph traversal. No persisted tenant scores or global popularity counts."""
import hashlib
import json
from collections import defaultdict
from datetime import UTC, datetime
from math import log2

from sqlalchemy import select, text

from app.embeddings.versions import get_active
from app.matching.config import CATEGORY_INDUSTRY_MAP
from app.matching.inputs import CREATOR_PIPELINE, creator_inputs
from app.models import CreatorNiche, CreatorProfile, Niche, User
from app.reverse.policy import KEY, KINDS, MAX_AGE, RECHECK, WEIGHTS

VERSION = "reverse-1.0"
PER_CREATOR = 20


def topical(categories, category):
    if not category:
        return None
    if category in categories:
        return 1.
    # Adjacent categories share curated industry terms. An incidental shared term has little weight.
    target = CATEGORY_INDUSTRY_MAP.get(category, {})
    return max((.5 * min(weight, target.get(term, 0)) for c in categories
                for term, weight in CATEGORY_INDUSTRY_MAP.get(c, {}).items()), default=0.)


def similarity(profile, row, semantic=None, weights=None):
    same = profile["platform"] == row["platform"]
    audience = None
    if same and row["audience_size"] is not None and profile["audience_size"] is not None:
        distance = abs(log2((row["audience_size"] + 1) / (profile["audience_size"] + 1)))
        audience = max(0., 1 - distance / 3)
    topic = topical(profile["categories"], row["category"])
    if row["niche_slug"] and row["niche_slug"] in profile["niches"]:
        topic = 1.
    features = {"taxonomy": topic, "platform": float(same), "audience": audience, "embedding": semantic,
                "geography": float(profile["country"] == row["country"]) if profile["country"] and row["country"] else None}
    weights = WEIGHTS if weights is None else weights
    score = sum(weights[k] * v for k, v in features.items() if v is not None)
    return {"score": round(score, 4), "features": features, "comparison": "same_platform" if same else "cross_platform",
            "missing": [k for k, v in features.items() if v is None]}


# Only direct MS4 web captures and original mirrored articles from enabled publishers can contribute.
# Never join MS1 relationship counters, MS3 API metadata, another tenant's profile, or private CRM.
_JOINS = """
    FROM reverse_attributions a
    JOIN brand_creator_relationships r ON r.id=a.relationship_id
    JOIN evidence_records e ON e.id=a.evidence_id
    JOIN sponsorship_signals g ON g.id=a.signal_id AND g.brand_id=r.brand_id
    JOIN signal_evidence l ON l.signal_id=g.id AND l.evidence_id=e.id
    JOIN brands b ON b.id=r.brand_id AND b.is_active AND b.merged_into_id IS NULL
    JOIN creator_platform_identities i ON i.observed_creator_id=r.observed_creator_id AND i.platform=g.platform
    LEFT JOIN sources src ON src.id=e.source_id
"""
_VALID = """
    e.is_synthetic=:synthetic AND r.is_synthetic=e.is_synthetic AND g.is_synthetic=e.is_synthetic
    AND e.revision=a.revision AND e.origin_evidence_id IS NULL AND NOT (e.provenance ? 'ms4_copy')
    AND e.verification_status IN ('unverified','verified')
    AND g.verification_status <> 'disputed' AND g.identity_status='resolved'
    AND g.topic_key LIKE ('reverse:' || CAST(e.id AS text) || ':%')
    AND NOT EXISTS (SELECT 1 FROM signal_evidence other WHERE other.signal_id=g.id AND other.evidence_id<>e.id)
    AND g.lifecycle IN ('observed','active') AND g.creator_eligibility <> 'ineligible'
    AND (g.expires_at IS NULL OR g.expires_at > :now)
    AND l.role='primary' AND l.quote IS NOT NULL AND strpos(e.observed_text,l.quote)>0
    AND e.last_observed_at > :since AND e.last_observed_at <= :now
    AND (e.published_at IS NULL OR e.published_at BETWEEN :oldest AND :now)
    AND ((e.adapter_key=:key AND e.provenance->>'access'='direct_public_page'
          AND e.source_type=CAST(:grants AS jsonb)->>e.publisher_key)
         OR (e.adapter_key='news_rss' AND e.article_id IS NOT NULL AND src.is_active
             AND e.source_type IN ('news_article','press_release')
             AND CAST(:grants AS jsonb)->>e.publisher_key='news_article'))
"""
_COLUMNS = """r.observed_creator_id AS creator, b.id AS brand_id, b.name AS brand, i.platform, i.handle,
    a.category,a.niche_slug,a.country,a.audience_size,a.campaign,r.relationship_type,
    g.compensation_type,e.id AS evidence_id,e.publisher_key,e.source_type,e.canonical_url AS url,
    e.published_at,e.last_observed_at AS observed_at,l.quote,g.evidence_quality AS quality"""


def parameters(st, now, synthetic):
    return dict(key=KEY, grants=json.dumps({h: KINDS[k] for h, k in st.grants.items()}), synthetic=synthetic,
                since=now-RECHECK, oldest=now-MAX_AGE, now=now, pool=st.reverse_pool, per_creator=PER_CREATOR)


def eligible_rows(s, st, now, synthetic, categories, niches):
    p = parameters(st, now, synthetic)
    adjacent = [c for c in CATEGORY_INDUSTRY_MAP if topical(categories, c)]
    p.update(cats=categories, adjacent=adjacent, niches=niches)
    # Bound identities before traversal; a prolific creator cannot fill the candidate pool with repeated links.
    sql = f"""WITH candidates AS MATERIALIZED (
        SELECT r.observed_creator_id, max(CASE WHEN a.category=ANY(:cats) OR a.niche_slug=ANY(:niches)
                                              THEN 1 ELSE 0 END) AS exact, max(e.last_observed_at) AS latest
        {_JOINS} WHERE {_VALID} AND (a.category=ANY(:cats) OR a.category=ANY(:adjacent) OR a.niche_slug=ANY(:niches))
        GROUP BY r.observed_creator_id ORDER BY exact DESC, latest DESC, r.observed_creator_id LIMIT :pool)
        SELECT obs.* FROM candidates c CROSS JOIN LATERAL (
            SELECT {_COLUMNS} {_JOINS} WHERE {_VALID} AND r.observed_creator_id=c.observed_creator_id
            ORDER BY e.published_at DESC NULLS LAST,e.last_observed_at DESC,e.id,a.relationship_id LIMIT :per_creator
        ) obs"""
    return [dict(r) for r in s.execute(text(sql), p).mappings() if st.kind(r["url"])]


def semantics(s, profile_id, rows):
    """Compare a creator vector to the active curated niche vector for the publicly attested content topic."""
    topics = sorted({r["niche_slug"] for r in rows if r["niche_slug"]})
    if not topics or not (version := get_active(s)):
        return {}
    inputs = creator_inputs(s, [profile_id])
    if not inputs:
        return {}
    from app.embeddings.inputs import NICHE_PIPELINE, niche_inputs
    vectors = s.execute(text("""
        SELECT n.slug,n.id,ne.input_hash,1-(ce.embedding <=> ne.embedding) AS similarity
        FROM creator_embeddings ce JOIN niche_embeddings ne USING (embedding_version_id,model_name,model_revision)
        JOIN niches n ON n.id=ne.niche_id AND n.is_active
        WHERE ce.creator_profile_id=:id AND ce.embedding_version_id=:v AND ce.model_name=:model
          AND ce.model_revision=:rev AND ce.input_hash=:hash AND ce.pipeline_version=:pipeline
          AND ne.pipeline_version=:np AND n.slug=ANY(:topics)
    """), dict(id=profile_id, v=version.id, model=version.model_name, rev=version.model_revision,
               hash=inputs[0].hash_for(version.model_name, version.model_revision), pipeline=CREATOR_PIPELINE,
               np=NICHE_PIPELINE, topics=topics)).all()
    if not vectors:
        return {}
    hashes = {i.entity_id: i.hash_for(version.model_name, version.model_revision)
              for i in niche_inputs(s, [r.id for r in vectors])}
    return {r.slug: max(0., min(1., r.similarity)) for r in vectors if hashes.get(r.id) == r.input_hash}


def rank(profile, rows, semantic, threshold, now, weights):
    similar = {}
    for r in rows:
        comparable = r
        if r["published_at"] and r["published_at"] <= now-RECHECK:
            comparable = {**r, "audience_size": None}
        sim = similarity(profile, comparable, semantic.get(r["niche_slug"]), weights)
        if sim["score"] < threshold or not (sim["features"]["taxonomy"] or sim["features"]["embedding"]):
            continue
        k = r["creator"]
        if k not in similar or sim["score"] > similar[k]["score"]:
            similar[k] = {**sim, "creator": k, "platform": r["platform"], "handle": r["handle"],
                          "evidence_id": r["evidence_id"], "url": r["url"], "observed_at": r["observed_at"],
                          "category": r["category"], "niche": r["niche_slug"], "audience": comparable["audience_size"],
                          "country": r["country"], "quote": r["quote"]}
    by_brand = defaultdict(list)
    for row in rows:
        if row["creator"] in similar:
            by_brand[row["brand_id"]].append(row)
    candidates = []
    for brand_id, observations in by_brand.items():
        creators = {r["creator"] for r in observations}
        # Multiple mentions/copies/unnamed campaigns per creator-brand pair do not prove repeated collaborations.
        groups = {c: {r["campaign"] for r in observations if r["creator"] == c and r["campaign"]} for c in creators}
        count = sum(max(1, len(names)) for names in groups.values())
        dates = [r["published_at"] for r in observations if r["published_at"]]
        age = (now - max(dates)).days if dates else None
        fit = sorted((similar[c]["score"] for c in creators), reverse=True)[:3]
        quality = max({"strong": 1., "moderate": .65, "weak": .25}[r["quality"]] for r in observations)
        parts = {"similarity": round(65 * sum(fit)/len(fit), 2),
                 "report_recency": round(12 * .5**(max(0, age)/180), 2) if age is not None else 0,
                 "quality": round(13 * quality, 2), "additional_creators": 3 * min(2, len(creators)-1),
                 "repeated_collaboration": 2 * min(2, count-len(creators))}
        candidates.append({"brand_id": brand_id, "brand": observations[0]["brand"], "score": round(sum(parts.values()), 2),
            "points": parts, "unique_creators": len(creators), "distinct_collaborations": count,
            "types": sorted({r["relationship_type"] for r in observations}),
            "compensation": sorted({r["compensation_type"] for r in observations}),
            "publishers": sorted({r["publisher_key"] for r in observations}), "evidence": observations})
    config = json.dumps({"version": VERSION, "weights": weights, "threshold": threshold}, sort_keys=True)
    return {"version": VERSION, "config_id": hashlib.sha256(config.encode()).hexdigest()[:12],
            "eligibility": "not_evaluated", "similarity_weights": weights, "threshold": threshold,
            "similar": sorted(similar.values(), key=lambda x: (-x["score"], x["creator"])),
            "candidates": sorted(candidates, key=lambda x: (-x["score"], x["brand"]))}


def discover(s, user_id, st, *, country=None, now=None):
    now = now or datetime.now(UTC)
    result = s.execute(select(CreatorProfile, User.is_synthetic).join(User, CreatorProfile.user_id == User.id)
                       .where(User.id == user_id, User.is_active, CreatorProfile.onboarding_completed_at.is_not(None))).first()
    if not result:
        raise ValueError("no active onboarded profile")
    p, synthetic = result
    niches = list(s.scalars(select(Niche.slug).join(CreatorNiche, Niche.id == CreatorNiche.niche_id)
                             .where(CreatorNiche.creator_profile_id == p.id, Niche.is_active)))
    rows = eligible_rows(s, st, now, synthetic, p.categories, niches)
    profile = dict(categories=p.categories, audience_size=p.audience_size, platform="instagram", niches=niches, country=country)
    return rank(profile, rows, semantics(s, p.id, rows), st.reverse_min_similarity, now, st.reverse_similarity_weights)
