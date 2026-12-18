"""Phase 15D: fair research scheduling.

Task kinds belong to groups. A claim picks, in order:
1. an URGENT task (priority >= RESEARCH_URGENT_PRIORITY, e.g. admin requests): strict priority, as before;
2. otherwise a GROUP by smooth weighted round-robin over the groups that have due tasks
   (RESEARCH_FAIR_SHARES, e.g. urgent:4,enrichment:2,discovery:2,sources:1). The round-robin state is one
   pipeline_state row locked FOR UPDATE, so the shares hold across cycles, restarts and concurrent workers;
3. within the group, the highest AGED priority: priority + min(RESEARCH_PRIORITY_AGING_MAX,
   RESEARCH_PRIORITY_AGING_PER_HOUR x hours queued), then the oldest.

So continuous high-priority enrichment can no longer starve discovery: with shares 4/2/2/1 the discovery group
gets at least 2 of every 9 claims while it has due work, and unused shares are redistributed (work-conserving).
"""

from __future__ import annotations

import json

from sqlalchemy import text
from sqlalchemy.orm import Session

GROUPS = {
    "identity_resolution": "urgent", "event_investigation": "urgent",
    "brand_enrichment": "enrichment", "opportunity_validation": "enrichment",
    "brand_discovery": "discovery", "niche_discovery": "discovery",
    "source_discovery": "sources",
}
# kinds that cannot do anything useful without a search provider
SEARCH_KINDS = frozenset({"event_investigation", "brand_enrichment", "opportunity_validation", "brand_discovery",
                          "niche_discovery"})
STATE_KEY = "research_fair_state"


def parse_shares(spec: str) -> dict[str, int]:
    out: dict[str, int] = {}
    for part in (spec or "").split(","):
        if not part.strip():
            continue
        name, _, weight = part.partition(":")
        name = name.strip()
        if name not in set(GROUPS.values()):
            raise ValueError(f"unknown research group {name!r}")
        out[name] = max(0, int(weight))
    for g in set(GROUPS.values()):
        out.setdefault(g, 1)
    if not any(out.values()):
        raise ValueError("at least one research group needs a positive share")
    return out


def pick_group(current: dict[str, float], shares: dict[str, int], candidates: set[str]) -> str:
    """Smooth weighted round-robin (deterministic; ties by name). Mutates `current`."""
    live = sorted(g for g in candidates if shares.get(g, 0) > 0) or sorted(candidates)  # work-conserving
    weights = {g: shares.get(g, 0) or 1 for g in live}
    for g in live:
        current[g] = current.get(g, 0.0) + weights[g]
    best = max(live, key=lambda g: (current[g], -live.index(g)))
    current[best] -= sum(weights.values())
    return best


_AGED = ("priority + LEAST(CAST(:amax AS double precision), "
         "CAST(:aging AS double precision) * extract(epoch FROM now() - created_at) / 3600.0)")


def claim_sql(where: str) -> str:
    return f"""
        UPDATE research_tasks SET status = 'running', attempts = attempts + 1, started_at = now(),
            lease_until = now() + make_interval(secs => :lease), error = NULL
        WHERE id = (SELECT id FROM research_tasks WHERE status = 'queued' AND next_attempt_at <= now() AND {where}
                    ORDER BY {_AGED} DESC, created_at, id LIMIT 1 FOR UPDATE SKIP LOCKED)
        RETURNING id, kind, brand_id, event_id, params, attempts, priority"""


def claim_fair(s: Session, st, *, allowed_kinds: frozenset[str] | None = None):
    """Caller commits. Returns the claimed row (id, kind, brand_id, event_id, params, attempts, priority) or None."""
    base = {"lease": st.research_lease_seconds, "amax": st.research_priority_aging_max,
            "aging": st.research_priority_aging_per_hour,
            "kinds": sorted(allowed_kinds) if allowed_kinds is not None else sorted(GROUPS)}
    kinds_clause = "kind = ANY(CAST(:kinds AS text[]))"
    row = s.execute(text(claim_sql(f"{kinds_clause} AND priority >= :urgent")),
                    base | {"urgent": st.research_urgent_priority}).first()
    if row is not None:
        return row
    due = {r[0] for r in s.execute(text(f"""SELECT DISTINCT kind FROM research_tasks
        WHERE status = 'queued' AND next_attempt_at <= now() AND {kinds_clause}"""), base)}
    groups = {GROUPS.get(k, "enrichment") for k in due}
    if not groups:
        return None
    shares = parse_shares(st.research_fair_shares)
    s.execute(text("INSERT INTO pipeline_state (key, value, updated_at) VALUES (:k, '{}'::jsonb, now()) "
                   "ON CONFLICT (key) DO NOTHING"), {"k": STATE_KEY})
    state = s.execute(text("SELECT value FROM pipeline_state WHERE key = :k FOR UPDATE"), {"k": STATE_KEY}).scalar()
    current = {k: float(v) for k, v in ((state or {}).get("current") or {}).items()}
    served = dict((state or {}).get("served") or {})
    order = []
    while groups:
        g = pick_group(current, shares, groups)
        order.append(g)
        group_kinds = sorted(k for k in due if GROUPS.get(k, "enrichment") == g)
        row = s.execute(text(claim_sql("kind = ANY(CAST(:gk AS text[]))")), base | {"gk": group_kinds}).first()
        if row is not None:
            served[g] = int(served.get(g, 0)) + 1
            break
        groups.discard(g)  # raced with another worker: try the next group
    s.execute(text("UPDATE pipeline_state SET value = CAST(:v AS jsonb), updated_at = now() WHERE key = :k"),
              {"k": STATE_KEY, "v": json.dumps({"current": current, "served": served})})
    return row
