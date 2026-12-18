"""Load scoring inputs (EventFacts, CreatorFacts, niche taxonomy) from the database. Read-only."""

from __future__ import annotations

import uuid
from collections import defaultdict
from urllib.parse import urlsplit

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.matching.scoring import CreatorFacts, EventFacts, EvidenceItem, Taxonomy, contains_term
from app.normalization import normalize_name

PRIMARY_SOURCE_TYPES = frozenset({"brand_website", "press_release"})


def _host(url: str) -> str:
    host = (urlsplit(url).hostname or "").lower()
    return host[4:] if host.startswith("www.") else host


def _is_brand_host(host: str, domain: str | None) -> bool:
    return bool(domain) and (host == domain or host.endswith("." + domain))


def load_taxonomy(s: Session) -> Taxonomy:
    rows = s.execute(text("SELECT id, parent_id, name FROM niches")).all()
    parent = {r[0]: r[1] for r in rows}
    ancestors = {}
    for nid in parent:
        seen, cur = set(), parent[nid]
        while cur is not None and cur not in seen and len(seen) < 20:
            seen.add(cur)
            cur = parent.get(cur)
        ancestors[nid] = frozenset(seen)
    return Taxonomy(ancestors=ancestors, names={r[0]: r[2] for r in rows})


def _story_keys(s: Session, article_ids: list[uuid.UUID]) -> dict[uuid.UUID, str]:
    """Union-find over Phase 6 duplicate links and identical content hashes: copies of one story share a key."""
    if not article_ids:
        return {}
    parent = {a: a for a in article_ids}

    def find(a):
        while parent[a] != a:
            parent[a] = parent[parent[a]]
            a = parent[a]
        return a

    def union(a, b):
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[max(ra, rb, key=str)] = min(ra, rb, key=str)

    ids = [str(a) for a in article_ids]
    for a, b in s.execute(text("""
            SELECT article_id, related_article_id FROM article_duplicate_links
            WHERE article_id = ANY(CAST(:ids AS uuid[])) AND related_article_id = ANY(CAST(:ids AS uuid[]))"""),
            {"ids": ids}):
        union(a, b)
    by_hash = defaultdict(list)
    for a, h in s.execute(text("SELECT id, content_hash FROM articles WHERE id = ANY(CAST(:ids AS uuid[]))"),
                          {"ids": ids}):
        by_hash[h].append(a)
    for group in by_hash.values():
        for other in group[1:]:
            union(group[0], other)
    return {a: f"article:{find(a)}" for a in article_ids}


def load_event_facts(s: Session, event_ids: list[uuid.UUID] | None = None, *,
                     accepted_only: bool = True) -> dict[uuid.UUID, EventFacts]:
    where = ["TRUE"]
    params: dict = {}
    if accepted_only:
        where.append("e.status = 'accepted'")
    if event_ids is not None:
        where.append("e.id = ANY(CAST(:ids AS uuid[]))")
        params["ids"] = [str(i) for i in event_ids]
    events = s.execute(text(f"""
        SELECT e.id, e.brand_id, b.name, b.is_active, b.canonical_domain, e.status, e.origin, e.signal_type, e.name,
               e.description, e.first_seen_at, e.event_date, e.event_date_source, e.expires_at,
               e.creator_collaboration_confirmed, e.has_unresolved_information, e.min_audience_size,
               e.observed_fact, e.explicit_open_call, e.evidence_confidence, e.review_source, b.verification_state,
               e.audience, e.marketing_relevance
        FROM events e JOIN brands b ON b.id = e.brand_id WHERE {' AND '.join(where)} ORDER BY e.id"""), params).all()
    if not events:
        return {}
    ids = [str(r[0]) for r in events]
    brand_ids = list({str(r[1]) for r in events})
    industries: dict = defaultdict(dict)
    for bid, key, label in s.execute(text("""
            SELECT bc.brand_id, t.key, t.label FROM brand_classifications bc JOIN brand_taxonomy_terms t ON t.id = bc.term_id
            WHERE t.classification_type = 'industry' AND t.is_active AND bc.brand_id = ANY(CAST(:b AS uuid[]))"""),
            {"b": brand_ids}):
        industries[bid][key] = label
    # Phase 15B: industries / niches inferred automatically (rules or local LLM, Phase 15A) are kept apart so
    # compatibility can weight them less than curated ones.
    inferred_industries: dict = defaultdict(set)
    for bid, key in s.execute(text("""SELECT brand_id, value FROM brand_enrichments
                                      WHERE attribute = 'industry' AND status = 'inferred'
                                        AND brand_id = ANY(CAST(:b AS uuid[]))"""), {"b": brand_ids}):
        inferred_industries[bid].add(key)
    niches: dict = defaultdict(set)
    inferred_niches: dict = defaultdict(set)
    for bid, nid, method in s.execute(text("""SELECT bn.brand_id, bn.niche_id, bn.assignment_method FROM brand_niches bn
                                              JOIN niches n ON n.id = bn.niche_id
                                              WHERE n.is_active AND bn.brand_id = ANY(CAST(:b AS uuid[]))"""),
                                      {"b": brand_ids}):
        niches[bid].add(nid)
        if method == "auto_inferred":
            inferred_niches[bid].add(nid)
    labels = dict(s.execute(text("""SELECT key, label FROM brand_taxonomy_terms
                                     WHERE classification_type = 'industry' AND is_active""")).all())
    names: dict = defaultdict(set)
    for bid, n in s.execute(text("""SELECT id, normalized_name FROM brands WHERE id = ANY(CAST(:b AS uuid[]))
                                    UNION ALL SELECT brand_id, normalized_alias FROM brand_aliases
                                    WHERE brand_id = ANY(CAST(:b AS uuid[]))"""), {"b": brand_ids}):
        names[bid].add(n)

    # evidence 1: supporting articles of Phase 6 groupings
    rows = s.execute(text("""
        SELECT ea.event_id, a.id, a.url, a.title, a.summary, a.published_at, s.id, s.name, s.source_type
        FROM event_articles ea JOIN articles a ON a.id = ea.article_id JOIN sources s ON s.id = a.source_id
        WHERE ea.event_id = ANY(CAST(:ids AS uuid[]))"""), {"ids": ids}).all()
    # evidence 2: verified evidence of ACCEPTED discovery candidates linked to the event
    cand_rows = s.execute(text("""
        SELECT c.event_id, d.id, d.evidence_type, d.url, d.source_title, d.excerpt, d.published_at, d.article_id,
               d.source_id, src.name, src.source_type
        FROM discovery_candidates c JOIN discovery_evidence d ON d.candidate_id = c.id
        LEFT JOIN sources src ON src.id = d.source_id
        WHERE c.status = 'accepted' AND c.event_id = ANY(CAST(:ids AS uuid[]))"""), {"ids": ids}).all()
    facts_rows = s.execute(text("""
        SELECT event_id, observed_fact FROM discovery_candidates
        WHERE status = 'accepted' AND event_id = ANY(CAST(:ids AS uuid[])) ORDER BY reviewed_at, id"""), {"ids": ids}).all()
    stories = _story_keys(s, list({r[1] for r in rows} | {r[7] for r in cand_rows if r[7]}))

    evidence: dict = defaultdict(dict)
    domains = {r[1]: r[4] for r in events}
    for ev_id, aid, url, title, summary, published, sid, sname, stype in rows:
        brand = next(r[1] for r in events if r[0] == ev_id)
        evidence[ev_id][("a", aid)] = EvidenceItem(
            "stored_article", aid, url, title, summary, sname, f"source:{sid}", stories[aid], published,
            stype in PRIMARY_SOURCE_TYPES, any(contains_term(normalize_name(title), n) for n in names[brand]))
    for ev_id, did, etype, url, title, excerpt, published, aid, sid, sname, stype in cand_rows:
        brand = next(r[1] for r in events if r[0] == ev_id)
        if aid and ("a", aid) in evidence[ev_id]:
            continue  # the same stored article already supports the event
        host = _host(url)
        publisher = f"source:{sid}" if sid else f"host:{host}"
        story = stories.get(aid) if aid else f"url:{url}"
        primary = (stype in PRIMARY_SOURCE_TYPES) or _is_brand_host(host, domains[brand])
        evidence[ev_id][("d", did)] = EvidenceItem(
            etype, aid or did, url, title, excerpt, sname or host, publisher, story or f"url:{url}", published,
            primary, any(contains_term(normalize_name(title or ""), n) for n in names[brand]))
    reviewed = defaultdict(list)
    for ev_id, fact in facts_rows:
        reviewed[ev_id].append(fact)

    out = {}
    for (eid, bid, bname, bactive, _domain, status, origin, signal, name, desc, first_seen, event_date, date_source,
         expires, confirmed, unresolved, min_aud, observed, open_call, confidence, review_source, verification,
         audience, relevance) in events:
        items = tuple(sorted(evidence[eid].values(), key=lambda i: (i.published_at is None, i.published_at, str(i.ref_id))))
        out[eid] = EventFacts(eid, bid, bname, bactive, dict(industries[bid]), frozenset(niches[bid]), status, origin,
                              signal, name, desc, tuple(reviewed[eid]), first_seen, event_date, date_source, expires,
                              confirmed, unresolved, min_aud, items,
                              observed_fact=observed, explicit_open_call=bool(open_call), evidence_confidence=confidence,
                              review_source=review_source, brand_provisional=verification == "provisional",
                              inferred_industries=frozenset(inferred_industries[bid] & set(industries[bid])),
                              inferred_niche_ids=frozenset(inferred_niches[bid]),
                              audience=audience, marketing_relevance=relevance,
                              context_industries=_context_industries(bname, name, desc, observed, items, labels))
    return out


def _context_industries(brand: str, title: str, desc: str | None, observed: str | None, items, labels) -> dict:
    """Industry indicated by the event's own evidence text (same deterministic rules as brand enrichment, without
    the brand-name boost). Empty when the rules are not decisive."""
    from app.brand_discovery.enrich import infer_industry

    texts = [title or "", desc or "", observed or ""] + [f"{i.title or ''} {i.text or ''}" for i in items[:5]]
    inf, _ = infer_industry("", texts)
    if inf is None or inf.value not in labels:
        return {}
    return {inf.value: labels[inf.value]}


def select_creators(s: Session, creator_ids: list[uuid.UUID] | None = None) -> list[uuid.UUID]:
    """Creators eligible for matching: active user, completed onboarding."""
    return list(s.scalars(text("""
        SELECT cp.id FROM creator_profiles cp JOIN users u ON u.id = cp.user_id
        WHERE u.is_active AND cp.onboarding_completed_at IS NOT NULL
          AND (CAST(:ids AS uuid[]) IS NULL OR cp.id = ANY(CAST(:ids AS uuid[])))
        ORDER BY cp.id"""), {"ids": [str(i) for i in creator_ids] if creator_ids is not None else None}))


def load_creator_facts(s: Session, creator_ids: list[uuid.UUID]) -> dict[uuid.UUID, CreatorFacts]:
    rows = s.execute(text("""
        SELECT cp.id, cp.categories, cp.keywords, cp.audience_size, cp.content_description,
               COALESCE((SELECT array_agg(cn.niche_id) FROM creator_niches cn JOIN niches n ON n.id = cn.niche_id
                         WHERE cn.creator_profile_id = cp.id AND n.is_active), '{}')
        FROM creator_profiles cp WHERE cp.id = ANY(CAST(:ids AS uuid[]))"""), {"ids": [str(i) for i in creator_ids]}).all()
    names = dict(s.execute(text("SELECT id, name FROM niches")).all())
    return {cid: CreatorFacts(cid, tuple(cats), tuple(kws or ()), frozenset(nids), {n: names[n] for n in nids}, aud,
                              content_description=desc)
            for cid, cats, kws, aud, desc, nids in rows}
