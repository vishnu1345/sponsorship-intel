"""Deterministic query planning for recruitment discovery. Inputs are AGGREGATED creator demand (k-anonymous category
counts from app.research.planner; creators below k contribute their category label only, never counts) plus fixed intent
templates. No creator identity, profile text or per-creator query is ever used. Rotation, cooldown and coverage live in
the adapter checkpoint (`coverage`), so each run picks the least-covered queries and the same query is not repeated
within the cooldown."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import datetime, timedelta

# (key, phrase). The phrase is searched verbatim next to a niche term and a geography.
INTENTS: tuple[tuple[str, str], ...] = (
    ("recruit", "looking for creators to collaborate"),
    ("apply", "influencer collaboration apply"),
    ("ambassador", "brand ambassador program apply"),
    ("ugc", "UGC creators wanted"),
    ("program", "creator program join"),
    ("agency", "influencer agency UGC campaign apply"),
)
NICHE_TERMS: dict[str, tuple[str, ...]] = {
    "beauty": ("beauty", "skincare", "makeup"), "fashion": ("fashion", "clothing", "ethnic wear"),
    "fitness": ("fitness", "gym", "yoga"), "technology": ("tech", "gadgets", "smartphone"),
    "food": ("food", "snacks", "beverage"), "lifestyle": ("lifestyle", "home decor"), "travel": ("travel", "hotels"),
    "gaming": ("gaming", "esports"), "finance": ("fintech", "investing app"), "education": ("edtech", "online courses"),
    "health_wellness": ("wellness", "ayurveda"), "parenting": ("baby products", "parenting"),
    "automotive": ("automotive", "bikes"), "sports": ("sports", "cricket"), "photography": ("photography", "cameras"),
    "entertainment": ("entertainment", "music"),
}
# Cold-start order when demand does not name a category (labels only): the experiment's four niches first.
COLD_START_ORDER = ("beauty", "fitness", "fashion", "technology", "food", "lifestyle", "health_wellness", "travel", "gaming")


@dataclass(frozen=True)
class DemandItem:
    category: str
    creators: int | None        # None when below the k-anonymity threshold (label only)


@dataclass(frozen=True)
class PlannedQuery:
    key: str
    text: str
    category: str
    intent: str


def query_key(text: str) -> str:
    return hashlib.sha1(text.lower().encode()).hexdigest()[:12]


def demand_order(demand: list[DemandItem], forced: list[str]) -> list[str]:
    """Category priority: configured list, else aggregated demand (creators desc), then the cold-start order."""
    if forced:
        return [c for c in forced if c in NICHE_TERMS]
    order = [d.category for d in sorted((d for d in demand if d.creators is not None), key=lambda d: (-d.creators, d.category))]
    order += [d.category for d in sorted((d for d in demand if d.creators is None), key=lambda d: d.category)]
    order += [c for c in COLD_START_ORDER if c not in order]
    return [c for c in order if c in NICHE_TERMS]


def candidates(category: str, geographies: list[str], extra_terms: tuple[str, ...] = ()) -> list[PlannedQuery]:
    out = []
    terms = list(NICHE_TERMS[category]) + [t for t in extra_terms if t not in NICHE_TERMS[category]]
    for geo in geographies:
        for term in terms:
            for ikey, phrase in INTENTS:
                text = f"{term} brand {phrase} {geo}"
                out.append(PlannedQuery(query_key(text), text, category, ikey))
    return out


def plan(demand: list[DemandItem], geographies: list[str], coverage: dict, *, max_queries: int, now: datetime,
         cooldown_hours: float, forced_categories: list[str] = (), extra_terms: dict[str, tuple[str, ...]] | None = None
         ) -> list[PlannedQuery]:
    """Round-robin over categories (priority order); inside a category the least-run, then least-recently-run query that is
    out of cooldown goes first. Deterministic for a given coverage state."""
    order = demand_order(demand, list(forced_categories))
    # Rotate categories within each demand tier when the budget is smaller than the category list.
    demand_categories = {d.category for d in demand}
    coverage_by_category = {cat: sum(c.get("runs", 0) for c in coverage.values() if c.get("category") == cat)
                            for cat in order}
    order.sort(key=lambda cat: (cat not in demand_categories, coverage_by_category[cat]))
    pools: list[list[PlannedQuery]] = []
    for cat in order:
        usable = []
        for q in candidates(cat, geographies, (extra_terms or {}).get(cat, ())):
            cov = coverage.get(q.key) or {}
            last = cov.get("last_run")
            if last and datetime.fromisoformat(last) > now - timedelta(hours=cooldown_hours):
                continue
            usable.append((cov.get("runs", 0), last or "", q))
        usable.sort(key=lambda x: (x[0], x[1]))
        pools.append([q for _, _, q in usable])
    out: list[PlannedQuery] = []
    while len(out) < max_queries and any(pools):
        for pool in pools:
            if pool and len(out) < max_queries:
                out.append(pool.pop(0))
    return out


def coverage_summary(coverage: dict, geographies: list[str]) -> dict[str, dict]:
    """Per category: how many of its possible queries ran, and what they produced."""
    out = {}
    for cat in NICHE_TERMS:
        keys = {q.key for q in candidates(cat, geographies)}
        ran = [coverage[k] for k in keys if k in coverage]
        out[cat] = {"queries_possible": len(keys), "queries_run": len(ran),
                    "results": sum(c.get("results", 0) for c in ran), "pages_fetched": sum(c.get("fetched", 0) for c in ran),
                    "findings": sum(c.get("findings", 0) for c in ran)}
    return out
