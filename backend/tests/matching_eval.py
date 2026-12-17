"""Ranking evaluation for the labelled SYNTHETIC set: the Phase 9 matcher vs a category-only baseline.
Metrics: P@3, P@5 (relevant = label >= 1), MRR, NDCG@5 (graded), retrieval recall (relevant events among the
bounded candidate set), job time. Small hand-labelled synthetic set: indicative only, not a measurement of
real-world quality or of sponsorship conversion."""

from __future__ import annotations

import dataclasses
import math
import time
import uuid
from datetime import timedelta

from app.matching.config import DEFAULT_CONFIG, RetrievalConfig
from app.matching.scoring import compatibility_score
from app.matching.service import MatchingService
from app.db import get_sessionmaker
from tests.matching_eval_data import BRANDS, CREATORS, EVENTS
from tests.matching_helpers import NOW, add_creator, add_event, article, seed_niches, source
from tests.search_helpers import add_registry_brand, embed_registry


def build(provider) -> dict:
    seed_niches()
    brands = {k: add_registry_brand(n, description=d, industries=i, niches=ni) for k, (n, d, i, ni) in BRANDS.items()}
    embed_registry(provider)
    events = {}
    for key, (b, signal, title, summary, days, x) in EVENTS.items():
        arts = [article(title, summary, NOW - timedelta(days=days))]
        for n in range(x.get("syndicated_copies", 0)):  # same story republished: same content hash
            arts.append(article(title, summary, NOW - timedelta(days=days, hours=-n - 1),
                                src=source(f"SYNTHETIC syndication partner {n}")))
        events[key] = add_event(brands[b], title, signal=signal, articles=arts, status=x.get("status", "accepted"),
                                confirmed=x.get("confirmed", False),
                                expires_at=NOW + timedelta(days=x["expires_days"]) if "expires_days" in x else None)
    creators = {k: add_creator(f"eval-{k}@example.com", c, keywords=kw, niches=ni, description=d)
                for k, (c, kw, ni, d, _) in CREATORS.items()}
    return {"brands": brands, "events": events, "creators": creators}


def p_at(ranked, labels, k):
    return sum(1 for e in ranked[:k] if labels.get(e, 0) >= 1) / k


def mrr(ranked, labels):
    return next((1 / (i + 1) for i, e in enumerate(ranked) if labels.get(e, 0) >= 1), 0.0)


def ndcg_at(ranked, labels, k=5):
    dcg = sum((2 ** labels.get(e, 0) - 1) / math.log2(i + 2) for i, e in enumerate(ranked[:k]))
    ideal = sorted(labels.values(), reverse=True)[:k]
    idcg = sum((2 ** g - 1) / math.log2(i + 2) for i, g in enumerate(ideal))
    return dcg / idcg if idcg else 0.0


def baseline_rankings(svc: MatchingService, world) -> dict:
    """Category-only: eligible (accepted, not expired, actionable) events whose brand industry is mapped from the
    creator's categories, ranked by mapping weight, then recency, then id. No intent, no semantics, no niches."""
    from app.matching.facts import load_creator_facts
    from app.matching.scoring import Similarities, Taxonomy

    ctx = svc.event_context(NOW)
    out = {}
    with get_sessionmaker()() as s:
        facts = load_creator_facts(s, list(world["creators"].values()))
    for key, cid in world["creators"].items():
        scored = []
        for eid in ctx.eligible:
            f = ctx.facts[eid]
            cat = compatibility_score(facts[cid], f, Similarities(), Taxonomy(), DEFAULT_CONFIG).features["category"]
            if cat.get("available") and cat["value"] > 0:
                scored.append((-cat["value"], -f.first_seen_at.timestamp(), str(eid), eid))
        out[key] = [e for *_, e in sorted(scored)]
    return out


def evaluate(provider, *, retrieval_limit: int = 8) -> dict:
    from app.embeddings.client import LocalDocumentEmbedder

    world = build(provider)
    by_id = {v: k for k, v in world["events"].items()}
    cfg = dataclasses.replace(DEFAULT_CONFIG, retrieval=RetrievalConfig(candidate_limit=retrieval_limit,
                                                                        semantic_event_pool=5, semantic_brand_pool=3))
    svc = MatchingService(get_sessionmaker(), LocalDocumentEmbedder(provider), cfg)
    t0 = time.monotonic()
    bounded = svc.run(now=NOW, persist=True)
    job_s = time.monotonic() - t0
    exhaustive = svc.run(now=NOW, persist=False, exhaustive=True)
    base = baseline_rankings(svc, world)
    rows, ex = {"system": [], "baseline": [], "exhaustive": []}, {}
    recall_hits = recall_total = 0
    for key, cid in world["creators"].items():
        labels = {world["events"][e]: g for e, g in CREATORS[key][4].items()}
        sys_rank = [e.event_id for e in bounded.evaluations[cid]]
        ex_rank = [e.event_id for e in exhaustive.evaluations[cid]]
        cand, _ = (None, None)
        with get_sessionmaker()() as s:
            from app.embeddings.versions import get_active
            from app.matching.facts import load_creator_facts
            ctx = svc.event_context(NOW)
            cand, _ = svc.retrieve(s, load_creator_facts(s, [cid])[cid], get_active(s), ctx, [])
        relevant_eligible = [e for e in labels if e in set(ctx.eligible)]
        recall_hits += sum(1 for e in relevant_eligible if e in set(cand))
        recall_total += len(relevant_eligible)
        for name, ranked in (("system", sys_rank), ("baseline", base[key]), ("exhaustive", ex_rank)):
            rows[name].append({"p3": p_at(ranked, labels, 3), "p5": p_at(ranked, labels, 5), "mrr": mrr(ranked, labels),
                               "ndcg5": ndcg_at(ranked, labels)})
        ex[key] = {"system_top3": [by_id[e] for e in sys_rank[:3]], "baseline_top3": [by_id[e] for e in base[key][:3]]}
    mean = {n: {m: round(sum(r[m] for r in rs) / len(rs), 3) for m in ("p3", "p5", "mrr", "ndcg5")}
            for n, rs in rows.items()}
    return {"metrics": mean, "retrieval_recall": round(recall_hits / recall_total, 3), "job_seconds": round(job_s, 3),
            "candidate_limit": retrieval_limit, "examples": ex, "world": world, "by_id": by_id,
            "bounded": bounded, "report_id": str(bounded.run_id or uuid.uuid4())}
