"""Reproducible quality evaluation of the deterministic intelligence rules (Phase 15C).

    python -m app.evaluation.quality                       # app/evaluation/quality_v1.jsonl, text report
    python -m app.evaluation.quality --json out.json       # also machine-readable

Pure functions only (no DB, no network, no models): signal classification + eligibility (signals.rules /
eligibility), industry inference (brand_discovery.enrich), identity rules (identity), alias matching
(signals.rules.BrandForms) and creator compatibility (matching.scoring, without embeddings). The dataset is
synthetic and labelled by the author of the rules, which biases it toward the patterns the rules know: treat
the numbers as regression signals, not as accuracy estimates for live news.
"""

from __future__ import annotations

import argparse
import json
import math
import uuid
from collections import defaultdict
from datetime import UTC, datetime
from pathlib import Path

DEFAULT_DATASET = Path(__file__).with_name("quality_v1.jsonl")
NOW = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)


def _pr(tp: int, fp: int, fn: int) -> dict:
    p = tp / (tp + fp) if tp + fp else None
    r = tp / (tp + fn) if tp + fn else None
    f1 = 2 * p * r / (p + r) if p and r else None
    return {"tp": tp, "fp": fp, "fn": fn, "precision": _round(p), "recall": _round(r), "f1": _round(f1)}


def _round(x):
    return None if x is None else round(x, 3)


# ----------------------------------------------------------------------------------------------- signals
def eval_signals(rows: list[dict]) -> dict:
    from app.signals.config import EligibilityPolicy
    from app.signals.eligibility import EventEvidence, MemberEvidence, decide
    from app.signals.rules import BrandForms, classify

    policy = EligibilityPolicy()
    counts = defaultdict(lambda: [0, 0, 0])  # tp fp fn per metric
    role_ok = role_n = 0
    errors, by_tag = [], defaultdict(lambda: {"n": 0, "correct": 0})
    for r in rows:
        bf = lambda n: BrandForms(n, (n,))  # noqa: E731
        c = classify(r["title"], r.get("summary"), bf(r["brand"]), [bf(o) for o in r["others"]],
                     source_name="Eval Wire", published_at=NOW, content=r.get("content"))
        detected = c.signal_type is not None and c.brand_role in ("primary", "co_primary")
        m = MemberEvidence(uuid.uuid4(), NOW, "story:1", "source:1", True, c.signal_type, c.strength, c.brand_role,
                           c.method, c.quote, c.quote_field, c.explicit_open_call, True, c.event_date, c.expires_at,
                           tuple(c.reasons), c.features.get("audience"), c.features.get("marketing_relevance"),
                           c.features.get("relevance_cues") or {})
        d = decide(EventEvidence(uuid.uuid4(), True, False, (), (m,)), policy, NOW)
        kept = d is not None and d.status != "rejected"
        exp = r["expect"]
        for name, pred, truth in (("signal", detected, exp["signal"] and exp["responsible"]),
                                  ("opportunity", kept, exp["opportunity"])):
            k = counts[name]
            if pred and truth:
                k[0] += 1
            elif pred and not truth:
                k[1] += 1
            elif truth:
                k[2] += 1
        if c.signal_type is not None:  # role is only meaningful when an activity was found
            role_n += 1
            role_ok += (c.brand_role in ("primary", "co_primary")) == exp["responsible"]
        ok = kept == exp["opportunity"]
        for t in r["tags"]:
            by_tag[t]["n"] += 1
            by_tag[t]["correct"] += ok
        if not ok:
            errors.append({"id": r["id"], "title": r["title"][:90], "expected_opportunity": exp["opportunity"],
                           "decision": d.status if d else None, "reasons": (d.reasons if d else [])[:3],
                           "relevance": c.features.get("marketing_relevance"), "signal": c.signal_type})
    return {"n": len(rows), "signal_detection": _pr(*counts["signal"]), "opportunity": _pr(*counts["opportunity"]),
            "responsible_role_accuracy": _round(role_ok / role_n) if role_n else None, "role_cases": role_n,
            "opportunity_accuracy_by_tag": {t: {**v, "accuracy": _round(v["correct"] / v["n"])} for t, v in
                                            sorted(by_tag.items())},
            "errors": errors}


# ----------------------------------------------------------------------------------------------- industry
def eval_industry(rows: list[dict]) -> dict:
    from app.brand_discovery.enrich import infer_industry

    correct = abstained = wrong = decided = decided_ok = 0
    errors = []
    for r in rows:
        inf, _ = infer_industry(r["name"], r["contexts"])
        pred = inf.value if inf else None
        if pred is not None:
            decided += 1
            decided_ok += pred == r["expect"]
        if pred == r["expect"]:
            correct += 1
        elif pred is None:
            abstained += 1
            errors.append({"id": r["id"], "expected": r["expect"], "predicted": None})
        else:
            wrong += 1
            errors.append({"id": r["id"], "expected": r["expect"], "predicted": pred})
    return {"n": len(rows), "accuracy": _round(correct / len(rows)) if rows else None,
            "precision_when_decided": _round(decided_ok / decided) if decided else None,
            "abstained": abstained, "wrong": wrong, "errors": errors}


# ----------------------------------------------------------------------------------------------- identity
def eval_identity(rows: list[dict]) -> dict:
    from app.identity import auto_mergeable, identity_forms, pair_basis

    suspect = [0, 0, 0]
    merge = [0, 0, 0]
    errors = []
    for r in rows:
        a, b = r["a"], r["b"]
        basis = pair_basis(identity_forms(a["names"]), identity_forms(b["names"]), a["domain"], b["domain"])
        auto = auto_mergeable(basis, a["state"], b["state"])
        for k, pred in ((suspect, bool(basis)), (merge, auto)):
            if pred and r["same"]:
                k[0] += 1
            elif pred:
                k[1] += 1
            elif r["same"]:
                k[2] += 1
        if bool(basis) != r["same"] or (auto and not r["same"]):
            errors.append({"id": r["id"], "same": r["same"], "basis": basis, "auto_merge": auto})
    return {"n": len(rows), "suspected_duplicate": _pr(*suspect), "automatic_merge": _pr(*merge),
            "note": "automatic merges must have precision 1.0; recall is intentionally limited (admin review)",
            "errors": errors}


def eval_aliases(rows: list[dict]) -> dict:
    from app.signals.rules import BrandForms

    tp = fp = fn = 0
    errors = []
    for r in rows:
        pat = BrandForms(r["name"], tuple(r["forms"])).pattern()
        pred = bool(pat and pat.search(r["text"]))
        tp += pred and r["expect"]
        fp += pred and not r["expect"]
        fn += (not pred) and r["expect"]
        if pred != r["expect"]:
            errors.append({"id": r["id"], "text": r["text"], "expected": r["expect"]})
    return {"n": len(rows), **_pr(tp, fp, fn), "errors": errors}


# ----------------------------------------------------------------------------------------------- compatibility
def _ndcg(rels: list[int], k: int) -> float | None:
    ideal = sorted(rels, reverse=True)[:k]
    idcg = sum((2 ** g - 1) / math.log2(i + 2) for i, g in enumerate(ideal))
    if idcg == 0:
        return None
    dcg = sum((2 ** g - 1) / math.log2(i + 2) for i, g in enumerate(rels[:k]))
    return dcg / idcg


def eval_compat(rows: list[dict]) -> dict:
    from app.brand_discovery.enrich import infer_industry
    from app.matching.config import ScoringConfig
    from app.matching.scoring import (CreatorFacts, EventFacts, Similarities, Taxonomy, compatibility_score,
                                      fit_reasons)

    cfg = ScoringConfig()
    tp = fp = fn = 0
    ndcgs, mrrs, errors = [], [], []
    for r in rows:
        e = r["event"]
        ctx = {}
        if e.get("context"):
            inf, _ = infer_industry("", e["context"])
            if inf:
                ctx = {inf.value: inf.value}
        ev = EventFacts(uuid.uuid4(), uuid.uuid4(), "Eval", True, {k: k for k in e["industries"]}, frozenset(),
                        "accepted", "auto", e["signal_type"], e["title"], None, (), NOW, None, None, None, False,
                        False, None, (), audience=e["audience"], marketing_relevance=e["relevance"],
                        inferred_industries=frozenset(k for k, inferred in e["industries"].items() if inferred),
                        context_industries=ctx)
        scored = []
        for c in r["creators"]:
            cf = CreatorFacts(uuid.uuid4(), tuple(c["categories"]), tuple(c["keywords"]), frozenset(), {}, 10_000,
                              content_description=c.get("description"))
            compat = compatibility_score(cf, ev, Similarities(), Taxonomy(), cfg)
            reasons = fit_reasons(cf, ev, compat, cfg)
            eligible = compat.score >= cfg.ranking.min_compatibility and not reasons and \
                "category" in compat.available
            scored.append((eligible, compat.score, c["relevance"], c["id"], reasons))
            truth = c["relevance"] >= 1
            tp += eligible and truth
            fp += eligible and not truth
            fn += (not eligible) and truth
            if eligible != truth:
                errors.append({"id": f"{r['id']}/{c['id']}", "relevance": c["relevance"], "eligible": eligible,
                               "compatibility": compat.score, "reasons": reasons})
        ranked = sorted(scored, key=lambda x: (not x[0], -x[1]))
        recommended = [x for x in ranked if x[0]]
        rels = [x[2] for x in recommended] + [0] * (len(ranked) - len(recommended))
        n = _ndcg(rels, 3)
        if n is not None:
            ndcgs.append(n)
            first = next((i for i, x in enumerate(recommended) if x[2] >= 1), None)
            mrrs.append(0.0 if first is None else 1 / (first + 1))
    return {"queries": len(rows), "pairs": sum(len(r["creators"]) for r in rows), "eligibility": _pr(tp, fp, fn),
            "ndcg_at_3": _round(sum(ndcgs) / len(ndcgs)) if ndcgs else None,
            "mrr": _round(sum(mrrs) / len(mrrs)) if mrrs else None,
            "note": "embeddings are not used here (semantic feature unavailable); live ranking also uses them",
            "errors": errors}


def run(path: Path) -> dict:
    rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    by = defaultdict(list)
    for r in rows:
        by[r["type"]].append(r)
    return {"dataset": path.name, "cases": len(rows),
            "signals": eval_signals(by["signal"]), "industry": eval_industry(by["industry"]),
            "identity": eval_identity(by["identity"]), "aliases": eval_aliases(by["alias"]),
            "compatibility": eval_compat(by["compat"]),
            "limitations": [
                "synthetic, author-labelled dataset (rule-author bias); small samples: wide uncertainty",
                "rules are English-only: multilingual cases are expected misses",
                "compatibility is measured without embeddings",
                "no measurement on live crawled articles (no independent ground truth yet)"]}


def _fmt(m: dict) -> str:
    return " ".join(f"{k}={v}" for k, v in m.items() if k in ("precision", "recall", "f1", "tp", "fp", "fn"))


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m app.evaluation.quality")
    ap.add_argument("--dataset", type=Path, default=DEFAULT_DATASET)
    ap.add_argument("--json", type=Path, default=None)
    args = ap.parse_args(argv)
    rep = run(args.dataset)
    s, i, d, a, c = rep["signals"], rep["industry"], rep["identity"], rep["aliases"], rep["compatibility"]
    print(f"dataset {rep['dataset']}: {rep['cases']} cases")
    print(f"signals (n={s['n']}): detection {_fmt(s['signal_detection'])}")
    print(f"  opportunity (creator-marketing) {_fmt(s['opportunity'])}; role accuracy {s['responsible_role_accuracy']}")
    for t, v in s["opportunity_accuracy_by_tag"].items():
        print(f"    {t:<15} n={v['n']:<3} accuracy={v['accuracy']}")
    print(f"industry (n={i['n']}): accuracy {i['accuracy']}, abstained {i['abstained']}, wrong {i['wrong']}")
    print(f"identity (n={d['n']}): suspected {_fmt(d['suspected_duplicate'])}; auto-merge {_fmt(d['automatic_merge'])}")
    print(f"aliases (n={a['n']}): {_fmt(a)}")
    print(f"compatibility ({c['queries']} events, {c['pairs']} pairs): eligibility {_fmt(c['eligibility'])}; "
          f"NDCG@3 {c['ndcg_at_3']}; MRR {c['mrr']}")
    for section in ("signals", "industry", "identity", "aliases", "compatibility"):
        for e in rep[section]["errors"]:
            print(f"  miss [{section}] {json.dumps(e, ensure_ascii=False, default=str)}")
    print("limitations: " + "; ".join(rep["limitations"]))
    if args.json:
        args.json.write_text(json.dumps(rep, indent=2, ensure_ascii=False, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
