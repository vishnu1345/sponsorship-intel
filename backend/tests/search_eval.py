"""Relevance evaluation over the labelled SYNTHETIC set in search_eval_data.py (Phase 8).

Metrics per entity type and mode, averaged over the queries that have relevant items of that type:
P@5 (relevant in the top 5 / 5), R@5 (relevant in the top 5 / all relevant), MRR (1 / rank of the first relevant
item, 0 if none in the top `limit`), plus per-query search latency (whole search call, all three types).
"""

from __future__ import annotations

import statistics
import time
import uuid
from dataclasses import dataclass, field

from app.db import get_sessionmaker
from app.seed import run_seed
from tests.crawler_helpers import add_source
from tests.processing_helpers import make_extractor, make_processor
from tests.search_eval_data import ARTICLES, BRANDS, PAIRS, QUERIES
from tests.search_helpers import add_registry_brand, embed_registry

K = 5


@dataclass
class Corpus:
    article_ids: dict[str, uuid.UUID] = field(default_factory=dict)  # key -> id

    def article_key(self, article_id: str) -> str | None:
        rev = {str(v): k for k, v in self.article_ids.items()}
        return rev.get(article_id)


def load_corpus(provider) -> Corpus:
    """Seed niches + registry brands, add the synthetic brands and articles, process (embeddings + brand links)
    and embed brands and niches with `provider`, whose version must be the active one."""
    with get_sessionmaker()() as s:
        run_seed(s)
    for name, description, industries, models, aliases, niches in BRANDS:
        add_registry_brand(name, description=description, industries=industries, business_models=models,
                           aliases=aliases, niches=niches)
    source = add_source("SYNTHETIC evaluation source", f"https://fixtures.example.com/eval-{uuid.uuid4().hex}.xml")
    corpus = Corpus()
    for i, (key, (title, summary)) in enumerate(ARTICLES.items()):
        from tests.processing_helpers import add_article

        corpus.article_ids[key] = add_article(source, title, summary, hours=200 * i, slug=f"eval-{key}")
    make_processor(embedder=provider, extractor=make_extractor({})).run_cycle()  # 200 h apart: no duplicate/event noise
    embed_registry(provider)
    return corpus


def _metrics(ranked: list[str], relevant: set[str]) -> tuple[float, float, float]:
    top = ranked[:K]
    hits = sum(1 for r in top if r in relevant)
    rr = next((1 / (i + 1) for i, r in enumerate(ranked) if r in relevant), 0.0)
    return hits / K, hits / len(relevant), rr


def evaluate(service, corpus: Corpus, modes=("keyword", "semantic", "hybrid"), languages=("en", "hi"),
             vector_scan: str = "auto") -> dict:
    """{mode: {type: {p@5, r@5, mrr, queries}, latency_ms: {median, max}}} (+ per-language breakdown)."""
    out: dict = {}
    for mode in modes:
        per_type: dict[str, list[tuple[float, float, float]]] = {"articles": [], "brands": [], "niches": []}
        per_lang: dict[str, list[float]] = {lang: [] for lang in languages}
        latencies = []
        for query, lang, rel_articles, rel_brands, rel_niches in QUERIES:
            if lang not in languages:
                continue
            started = time.perf_counter()
            r = service.search(query, mode=mode, limit=10, vector_scan=vector_scan)
            latencies.append((time.perf_counter() - started) * 1000)
            ranked = {
                "articles": [corpus.article_key(a["id"]) for a in r.articles],
                "brands": [b["name"] for b in r.brands],
                "niches": [n["slug"] for n in r.niches],
            }
            for kind, relevant in (("articles", rel_articles), ("brands", rel_brands), ("niches", rel_niches)):
                if relevant:
                    m = _metrics(ranked[kind], set(relevant))
                    per_type[kind].append(m)
                    if kind == "articles":
                        per_lang[lang].append(m[2])
        out[mode] = {
            kind: {"p@5": round(statistics.mean(x[0] for x in ms), 3), "r@5": round(statistics.mean(x[1] for x in ms), 3),
                   "mrr": round(statistics.mean(x[2] for x in ms), 3), "queries": len(ms)}
            for kind, ms in per_type.items() if ms
        }
        out[mode]["article_mrr_by_language"] = {k: round(statistics.mean(v), 3) for k, v in per_lang.items() if v}
        out[mode]["latency_ms"] = {"median": round(statistics.median(latencies), 1), "max": round(max(latencies), 1)}
    return out


def pair_similarities(provider) -> dict[str, list[float]]:
    """Cosine similarity per labelled pair kind (copy / rewrite / different / crosslingual)."""
    out: dict[str, list[float]] = {}
    for kind, a, b in PAIRS:
        va, vb = provider.embed([a, b])
        out.setdefault(kind, []).append(round(sum(x * y for x, y in zip(va, vb, strict=True)), 3))
    return out
