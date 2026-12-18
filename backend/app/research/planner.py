"""Research planner: turns the platform's state into a bounded, deduplicated queue of research tasks.

Inputs (all internal, aggregated; no creator identity ever leaves this module):
  - events held back for missing corroboration or an unconfirmed provisional identity -> event_investigation
  - suspected duplicate brands (app.identity) -> identity_resolution
  - automatically registered brands without a verified website or an industry -> brand_enrichment
  - accepted opportunities whose newest evidence is ageing -> opportunity_validation
  - creator demand by category (k-anonymous counts) vs. the opportunities those creators actually have ->
    niche_discovery for underserved categories (one task per CATEGORY, reused by every creator in it)
  - a rotating set of global discovery queries, planned regardless of demand -> brand_discovery
  - domains that research keeps finding evidence on -> source_discovery

Idempotency: a task's dedup_key is unique among queued/running tasks (DB constraint); a key that finished
recently is not re-planned (cooldown, doubled for every consecutive empty result, so dead ends fade out).
"""

from __future__ import annotations

import json
import re
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.research.config import ResearchSettings
from app.taxonomy import CATEGORIES

CATEGORY_LABELS = {c.id: c.label for c in CATEGORIES}
GLOBAL_QUERIES = (
    "brand influencer marketing campaign India",
    "brand ropes in brand ambassador India",
    "brand launches creator programme India",
    "brand announces sponsorship deal India",
    "D2C brand launches new product campaign India",
    "brand collaborates with content creators India",
)
PENDING_REASONS = ("single_source_moderate_signal", "context_signal_needs_corroboration",
                   "provisional_identity_unconfirmed", "llm_only_single_source")


@dataclass
class PlanReport:
    planned: dict[str, int] = field(default_factory=dict)
    skipped_cooldown: int = 0
    skipped_active: int = 0
    skipped_no_search: int = 0
    queue_full: bool = False

    def as_dict(self) -> dict:
        return {"planned": self.planned, "skipped_cooldown": self.skipped_cooldown,
                "skipped_active": self.skipped_active, "skipped_no_search": self.skipped_no_search,
                "queue_full": self.queue_full}


@dataclass(frozen=True)
class Proposal:
    kind: str
    dedup_key: str
    priority: int
    params: dict
    brand_id: uuid.UUID | None = None
    event_id: uuid.UUID | None = None


def _cooldown_ok(s: Session, key: str, now: datetime, base_hours: float) -> bool:
    recent = s.execute(text("""SELECT status, finished_at FROM research_tasks WHERE dedup_key = :k
                               AND finished_at IS NOT NULL ORDER BY finished_at DESC LIMIT 5"""), {"k": key}).all()
    if not recent:
        return True
    empty = 0
    for r in recent:
        if r.status != "no_finding":
            break
        empty += 1
    hours = base_hours * (2 ** min(empty, 4))
    return now - recent[0].finished_at >= timedelta(hours=hours)


def enqueue(s: Session, p: Proposal, *, origin: str, requested_by: str | None = None) -> uuid.UUID | None:
    return s.execute(text("""
        INSERT INTO research_tasks (id, kind, status, origin, priority, dedup_key, brand_id, event_id, params,
                                    requested_by)
        VALUES (:id, :kind, 'queued', :origin, :prio, :key, :brand, :event, CAST(:params AS jsonb), :by)
        ON CONFLICT DO NOTHING RETURNING id
    """), {"id": uuid.uuid4(), "kind": p.kind, "origin": origin, "prio": max(0, min(100, p.priority)),
           "key": p.dedup_key[:300], "brand": p.brand_id, "event": p.event_id, "params": json.dumps(p.params),
           "by": requested_by}).scalar()


_DEMAND = """
    WITH c AS (SELECT cp.id, unnest(cp.categories) AS category FROM creator_profiles cp JOIN users u ON u.id = cp.user_id
               WHERE cp.onboarding_completed_at IS NOT NULL AND u.is_active AND NOT u.is_synthetic)
    SELECT c.category, count(DISTINCT c.id) AS creators,
           count(l.id) FILTER (WHERE l.status = 'active') AS active_leads
    FROM c LEFT JOIN leads l ON l.creator_id = c.id
    GROUP BY c.category
"""
_KEYWORD_SAFE = re.compile(r"^[a-z0-9][a-z0-9 &+-]{1,28}[a-z0-9]$")


def category_demand(s: Session, k: int, *, include_small: bool = False) -> list[dict]:
    """Per category: genuine creators (synthetic accounts excluded) and their active leads. `aggregated` is True
    only for categories with >= k creators (k-anonymous). Categories below k are returned only with
    include_small=True, and their counts never leave the planner (cold-start tasks carry the label only)."""
    out = []
    for r in s.execute(text(_DEMAND)).all():
        if r.category not in CATEGORY_LABELS or (r.creators < k and not include_small):
            continue
        out.append({"category": r.category, "creators": r.creators, "aggregated": r.creators >= k,
                    "leads_per_creator": round(r.active_leads / r.creators, 2)})
    return out


def shared_keywords(s: Session, category: str, k: int, limit: int = 2) -> list[str]:
    """Keywords that at least k distinct genuine creators of the category chose (an aggregate, never one
    creator's own words), restricted to plain short terms."""
    rows = s.execute(text("""
        SELECT lower(trim(kw)) AS kw, count(DISTINCT cp.id) AS n
        FROM creator_profiles cp JOIN users u ON u.id = cp.user_id, unnest(cp.keywords) kw
        WHERE :c = ANY(cp.categories) AND cp.onboarding_completed_at IS NOT NULL AND u.is_active
          AND NOT u.is_synthetic
        GROUP BY 1 HAVING count(DISTINCT cp.id) >= :k ORDER BY 2 DESC, 1 LIMIT 10"""), {"c": category, "k": k})
    return [r.kw for r in rows if _KEYWORD_SAFE.match(r.kw)][:limit]


def proposals(s: Session, st: ResearchSettings, now: datetime) -> list[Proposal]:
    out: list[Proposal] = []
    demand = {d["category"]: d for d in category_demand(s, st.research_demand_min_count,
                                                        include_small=st.research_niche_cold_start)}
    # 1. events waiting for corroboration / identity confirmation (most direct path to new opportunities)
    for r in s.execute(text("""
            SELECT e.id, e.brand_id, b.name, e.signal_type, e.decision_reasons, e.first_seen_at
            FROM events e JOIN brands b ON b.id = e.brand_id
            WHERE e.status = 'candidate' AND e.review_source = 'auto_policy' AND b.is_active
              AND e.first_seen_at > :since
              AND EXISTS (SELECT 1 FROM jsonb_array_elements_text(e.decision_reasons) r
                          WHERE r = ANY(CAST(:reasons AS text[])))
            ORDER BY e.first_seen_at DESC LIMIT 25
        """), {"since": now - timedelta(days=30), "reasons": list(PENDING_REASONS)}):
        out.append(Proposal("event_investigation", f"event_investigation:{r.id}", 60,
                            {"brand_name": r.name, "signal_type": r.signal_type,
                             "pending": [x for x in (r.decision_reasons or []) if x in PENDING_REASONS]},
                            brand_id=r.brand_id, event_id=r.id))
    # 2. suspected duplicate brands
    from app.identity import find_conflicts

    for c in find_conflicts(s, limit=10):
        a, b = sorted((c.brand_a, c.brand_b), key=str)
        out.append(Proposal("identity_resolution", f"identity:{a}:{b}", 70,
                            {"brand_a": str(a), "brand_b": str(b), "names": list(c.names), "basis": list(c.basis)}))
    # 3. automatically registered brands missing website / industry (linked to recent articles first)
    for r in s.execute(text("""
            SELECT b.id, b.name, b.website IS NULL AS no_site,
                   NOT EXISTS (SELECT 1 FROM brand_classifications bc JOIN brand_taxonomy_terms t ON t.id = bc.term_id WHERE bc.brand_id = b.id AND t.classification_type = 'industry') AS no_industry,
                   (SELECT count(*) FROM article_brands ab WHERE ab.brand_id = b.id) AS mentions
            FROM brands b WHERE b.is_active AND b.discovery_method = 'auto'
              AND (b.website IS NULL OR NOT EXISTS (SELECT 1 FROM brand_classifications bc JOIN brand_taxonomy_terms t ON t.id = bc.term_id WHERE bc.brand_id = b.id AND t.classification_type = 'industry'))
            ORDER BY mentions DESC, b.created_at DESC LIMIT 15
        """)):
        out.append(Proposal("brand_enrichment", f"brand_enrichment:{r.id}", 40 + min(20, r.mentions * 5),
                            {"brand_name": r.name, "missing": [m for m, v in (("website", r.no_site),
                                                                             ("industry", r.no_industry)) if v]},
                            brand_id=r.id))
    # 4. accepted opportunities whose newest evidence is ageing (still active? newer evidence?)
    for r in s.execute(text("""
            SELECT e.id, e.brand_id, b.name, e.signal_type, max(a.published_at) AS newest
            FROM events e JOIN brands b ON b.id = e.brand_id
            JOIN event_articles ea ON ea.event_id = e.id JOIN articles a ON a.id = ea.article_id
            WHERE e.status = 'accepted' AND b.is_active
              AND EXISTS (SELECT 1 FROM leads l WHERE l.event_id = e.id AND l.status = 'active')
            GROUP BY e.id, e.brand_id, b.name, e.signal_type
            HAVING max(a.published_at) < :aged
            ORDER BY max(a.published_at) LIMIT 10
        """), {"aged": now - timedelta(days=14)}):
        out.append(Proposal("opportunity_validation", f"validate:{r.id}", 35,
                            {"brand_name": r.name, "signal_type": r.signal_type,
                             "newest_evidence": r.newest.isoformat() if r.newest else None},
                            brand_id=r.brand_id, event_id=r.id))
    # 5. underserved creator categories (aggregate demand; one task per category serves every such creator)
    #    Phase 15D cold start: a category with even one genuine creator gets a task built from its PUBLIC
    #    taxonomy label only (no counts, no keywords); one task per category per week serves every creator in it.
    for cat, d in sorted(demand.items(), key=lambda kv: (kv[1]["leads_per_creator"], -kv[1]["creators"])):
        if d["leads_per_creator"] >= 3:
            continue
        week = now.strftime("%G-W%V")
        if d["aggregated"]:
            params = {"category": cat, "label": CATEGORY_LABELS[cat],
                      "demand": {"creators": d["creators"], "leads_per_creator": d["leads_per_creator"]},
                      "keywords": shared_keywords(s, cat, st.research_demand_min_count)}
            prio = 45 + min(25, d["creators"])
        else:
            params, prio = {"category": cat, "label": CATEGORY_LABELS[cat], "cold_start": True}, 45
        out.append(Proposal("niche_discovery", f"niche:{cat}:{week}", prio, params))
    # 6. global discovery: always planned (demand may be empty); rotates through generic queries
    day = now.toordinal()
    for i in range(2):
        q = GLOBAL_QUERIES[(day + i) % len(GLOBAL_QUERIES)]
        out.append(Proposal("brand_discovery", f"global:{(day + i) % len(GLOBAL_QUERIES)}", 30, {"query": q}))
    # 7. source discovery: publishers research keeps landing on (>= 2 ingested articles, not yet proposed)
    for r in s.execute(text("""
            SELECT src.id, src.homepage_url, count(a.id) AS n FROM sources src JOIN articles a ON a.source_id = src.id
            WHERE src.origin = 'research' AND NOT src.is_active
              AND NOT (src.crawl_config ? 'proposal_checked_at')
            GROUP BY src.id, src.homepage_url HAVING count(a.id) >= 2 ORDER BY count(a.id) DESC LIMIT 3
        """)):
        out.append(Proposal("source_discovery", f"source:{r.id}", 20, {"source_id": str(r.id),
                                                                     "homepage": r.homepage_url}))
    return out


def plan(s: Session, st: ResearchSettings, now: datetime | None = None, *, search_available: bool = True) -> PlanReport:
    """Caller commits. Without a search provider, kinds that need search are not proposed (no churn of tasks
    that could only end 'skipped')."""
    from app.research.scheduling import SEARCH_KINDS

    now = now or datetime.now(UTC)
    report = PlanReport()
    queued = s.execute(text("SELECT count(*) FROM research_tasks WHERE status IN ('queued', 'running')")).scalar_one()
    for p in sorted(proposals(s, st, now), key=lambda p: -p.priority):
        if not search_available and p.kind in SEARCH_KINDS:
            report.skipped_no_search += 1
            continue
        if queued >= st.research_max_queued:
            report.queue_full = True
            break
        if not _cooldown_ok(s, p.dedup_key, now, st.research_cooldown_hours):
            report.skipped_cooldown += 1
            continue
        if enqueue(s, p, origin="demand" if p.kind == "niche_discovery" else "planner") is None:
            report.skipped_active += 1
            continue
        queued += 1
        report.planned[p.kind] = report.planned.get(p.kind, 0) + 1
    return report
