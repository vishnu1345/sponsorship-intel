"""Search service: semantic (pgvector cosine), keyword (PostgreSQL full-text + exact names) and hybrid
(Reciprocal Rank Fusion) over articles, brands and niches. One result list per entity type: scores of
different entity types are never mixed into one ranking.

Compatibility: the query is embedded by the model of the ACTIVE embedding version and compared only with
vectors of that version (`embedding_version_id = <active id>`). If the query embedder answers with another
model (e.g. the processor has not reloaded after an activation), semantic search is unavailable for that
request instead of comparing incompatible spaces.

Scores: `semantic_similarity` is cosine similarity in [-1, 1] for this model. It is NOT a probability of
relevance or of sponsorship intent, and is not comparable across models or entity types. `keyword_score` is
PostgreSQL ts_rank_cd (unbounded, query-dependent). Hybrid ranks by RRF over the two candidate lists.
"""

from __future__ import annotations

import time
import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime

from sqlalchemy import bindparam, text
from sqlalchemy.orm import Session, sessionmaker

from app.embeddings.client import QueryEmbedder, QueryEmbeddingUnavailable
from app.embeddings.versions import EmbeddingVersionInfo, get_active
from app.normalization import normalize_name
from app.processing.embeddings import vector_literal
from app.search.text import ARTICLE_TSV, BRAND_TSV, NICHE_TSV, exact_key, or_query

MODES = ("semantic", "keyword", "hybrid")
TYPES = ("articles", "brands", "niches")


class SemanticUnavailable(Exception):
    """Semantic search was requested but no compatible query vector could be produced."""


@dataclass(frozen=True)
class SearchConfig:
    candidate_pool: int = 50       # per list (keyword, semantic) before fusion
    rrf_k: int = 60                # RRF constant (Cormack et al. 2009)
    hnsw_ef_search: int = 64       # >= candidate_pool is required for HNSW to return a full pool
    statement_timeout_ms: int = 5000
    max_limit: int = 20


@dataclass(frozen=True)
class SearchFilters:
    brand_id: uuid.UUID | None = None
    source_id: uuid.UUID | None = None
    industry: str | None = None
    published_after: datetime | None = None
    published_before: datetime | None = None
    active_sources_only: bool = True


@dataclass
class Ranked:
    id: uuid.UUID
    keyword_rank: int | None = None
    keyword_score: float | None = None
    semantic_rank: int | None = None
    semantic_similarity: float | None = None
    exact_match: bool = False
    rrf_score: float | None = None

    def scores(self) -> dict:
        return {
            "semantic_similarity": None if self.semantic_similarity is None else round(self.semantic_similarity, 4),
            "semantic_rank": self.semantic_rank,
            "keyword_score": None if self.keyword_score is None else round(self.keyword_score, 4),
            "keyword_rank": self.keyword_rank,
            "rrf_score": None if self.rrf_score is None else round(self.rrf_score, 5),
            "exact_match": self.exact_match,
        }


@dataclass
class SearchResult:
    query: str
    requested_mode: str
    mode: str
    types: tuple[str, ...]
    limit: int
    version: EmbeddingVersionInfo | None
    semantic_available: bool
    degraded_reason: str | None = None
    articles: list[dict] = field(default_factory=list)
    brands: list[dict] = field(default_factory=list)
    niches: list[dict] = field(default_factory=list)
    ranked: dict[str, list[Ranked]] = field(default_factory=dict)
    embedding_ms: int | None = None
    took_ms: int = 0


def fuse(keyword: Sequence[tuple[uuid.UUID, float | None, bool]], semantic: Sequence[tuple[uuid.UUID, float]],
         mode: str, k: int) -> list[Ranked]:
    """keyword: (id, score, exact) best first; semantic: (id, cosine) best first.
    keyword/semantic modes keep their own order; hybrid = RRF, exact name matches first."""
    by_id: dict[uuid.UUID, Ranked] = {}
    for rank, (item_id, score, exact) in enumerate(keyword, 1):
        r = by_id.setdefault(item_id, Ranked(item_id))
        r.keyword_rank, r.keyword_score, r.exact_match = rank, score, exact
    for rank, (item_id, similarity) in enumerate(semantic, 1):
        r = by_id.setdefault(item_id, Ranked(item_id))
        r.semantic_rank, r.semantic_similarity = rank, similarity
    items = list(by_id.values())
    if mode == "keyword":
        return sorted((r for r in items if r.keyword_rank), key=lambda r: r.keyword_rank)
    if mode == "semantic":
        return sorted((r for r in items if r.semantic_rank), key=lambda r: r.semantic_rank)
    for r in items:
        r.rrf_score = sum(1.0 / (k + rank) for rank in (r.keyword_rank, r.semantic_rank) if rank)
    return sorted(items, key=lambda r: (not r.exact_match, -r.rrf_score, -(r.semantic_similarity or -2), str(r.id)))


class SearchService:
    def __init__(self, sessions: sessionmaker[Session], query_embedder: QueryEmbedder | None,
                 config: SearchConfig | None = None) -> None:
        self.sessions = sessions
        self.query_embedder = query_embedder
        self.config = config or SearchConfig()

    # ------------------------------------------------------------------------------------- entry point
    def search(self, query: str, *, types: Sequence[str] = TYPES, mode: str = "hybrid", limit: int = 5,
               filters: SearchFilters | None = None, vector_scan: str = "auto") -> SearchResult:
        """vector_scan: "auto" (the planner decides; on small tables it sorts exactly, which is cheaper),
        "exact" (index scans disabled: exact cosine ranking) or "index" (sorting penalised, so the HNSW index
        is used where one exists). The last two exist for evaluation and HNSW recall/latency checks."""
        if vector_scan not in ("auto", "exact", "index"):
            raise ValueError("vector_scan must be auto, exact or index")
        if mode not in MODES:
            raise ValueError(f"mode must be one of {MODES}")
        if not set(types) <= set(TYPES) or not types:
            raise ValueError(f"types must be a subset of {TYPES}")
        query = " ".join(query.split())
        limit = max(1, min(limit, self.config.max_limit))
        filters = filters or SearchFilters()
        started = time.monotonic()
        with self.sessions() as session:
            version = get_active(session)
        result = SearchResult(query, mode, mode, tuple(types), limit, version, False)

        vector = None
        if mode in ("semantic", "hybrid"):
            vector, reason, result.embedding_ms = self._query_vector(query, version)
            result.semantic_available = vector is not None
            if vector is None:
                if mode == "semantic":
                    raise SemanticUnavailable(reason)
                result.mode, result.degraded_reason = "keyword", reason

        pool = self.config.candidate_pool
        with self.sessions() as s, s.begin():
            s.execute(text("SELECT CAST(NULL AS vector)"))  # loads pgvector so its settings are recognised
            s.execute(text(f"SET LOCAL statement_timeout = {int(self.config.statement_timeout_ms)}"))
            s.execute(text(f"SET LOCAL hnsw.ef_search = {max(int(self.config.hnsw_ef_search), pool)}"))
            s.execute(text("SET LOCAL hnsw.iterative_scan = relaxed_order"))
            if vector_scan == "exact":
                s.execute(text("SET LOCAL enable_indexscan = off"))
            elif vector_scan == "index":
                s.execute(text("SET LOCAL enable_sort = off"))
            use_keyword = result.mode in ("keyword", "hybrid")
            use_semantic = vector is not None and result.mode in ("semantic", "hybrid")
            for kind in types:
                keyword = getattr(self, f"_keyword_{kind}")(s, query, filters, pool) if use_keyword else []
                semantic = getattr(self, f"_semantic_{kind}")(s, vector, version, filters, pool) if use_semantic else []
                ranked = fuse(keyword, semantic, result.mode, self.config.rrf_k)[:limit]
                result.ranked[kind] = ranked
                setattr(result, kind, getattr(self, f"_hydrate_{kind}")(s, ranked))
        result.took_ms = int((time.monotonic() - started) * 1000)
        return result

    def _query_vector(self, query: str, version: EmbeddingVersionInfo | None) -> tuple[str | None, str | None, int | None]:
        if version is None:
            return None, "no active embedding version", None
        if self.query_embedder is None:
            return None, "query embedding is not configured", None
        started = time.monotonic()
        try:
            emb = self.query_embedder.embed_query(query)
        except QueryEmbeddingUnavailable as exc:
            return None, f"embedding model unavailable: {exc}", int((time.monotonic() - started) * 1000)
        ms = int((time.monotonic() - started) * 1000)
        if (emb.model_name, emb.model_revision) != (version.model_name, version.model_revision):
            return None, (f"query model {emb.model_name}@{emb.model_revision[:12]} does not match the active "
                          f"embedding version {version.key}"), ms
        return vector_literal(emb.vector), None, ms

    # ------------------------------------------------------------------------------------- articles
    @staticmethod
    def _article_filters(f: SearchFilters) -> tuple[str, dict]:
        where, params = [], {}
        if f.active_sources_only:
            where.append("s.is_active")
        if f.brand_id:
            where.append("EXISTS (SELECT 1 FROM article_brands fb WHERE fb.article_id = a.id AND fb.brand_id = :f_brand)")
            params["f_brand"] = f.brand_id
        if f.source_id:
            where.append("a.source_id = :f_source")
            params["f_source"] = f.source_id
        if f.industry:
            where.append("EXISTS (SELECT 1 FROM article_brands fb JOIN brand_classifications fc ON fc.brand_id = fb.brand_id "
                         "JOIN brand_taxonomy_terms ft ON ft.id = fc.term_id WHERE fb.article_id = a.id "
                         "AND ft.classification_type = 'industry' AND ft.key = :f_industry)")
            params["f_industry"] = f.industry
        if f.published_after:
            where.append("a.published_at >= :f_after")
            params["f_after"] = f.published_after
        if f.published_before:
            where.append("a.published_at <= :f_before")
            params["f_before"] = f.published_before
        return "".join(f" AND {w}" for w in where), params

    def _keyword_articles(self, s: Session, query: str, f: SearchFilters, pool: int):
        where, params = self._article_filters(f)
        out: list[tuple[uuid.UUID, float | None, bool]] = []
        exact_brands = self._exact_brand_ids(s, query)
        if exact_brands:  # articles linked to a brand whose name/alias IS the query
            rows = s.execute(text(f"""
                SELECT DISTINCT a.id, COALESCE(a.published_at, a.fetched_at) AS t
                FROM articles a JOIN sources s ON s.id = a.source_id JOIN article_brands ab ON ab.article_id = a.id
                WHERE ab.brand_id IN :brands {where}
                ORDER BY t DESC, a.id LIMIT :pool
            """).bindparams(bindparam("brands", expanding=True)), {**params, "brands": exact_brands, "pool": pool}).all()
            out = [(r[0], None, True) for r in rows]
        tsq = or_query(query)
        if tsq:
            rows = s.execute(text(f"""
                SELECT a.id, ts_rank_cd({ARTICLE_TSV}, websearch_to_tsquery('english', :tsq)) AS score
                FROM articles a JOIN sources s ON s.id = a.source_id
                WHERE {ARTICLE_TSV} @@ websearch_to_tsquery('english', :tsq) {where}
                ORDER BY score DESC, COALESCE(a.published_at, a.fetched_at) DESC, a.id LIMIT :pool
            """), {**params, "tsq": tsq, "pool": pool}).all()
            seen = {r[0] for r in out}
            out += [(r[0], float(r[1]), False) for r in rows if r[0] not in seen]
        return out[:pool]

    def _semantic_articles(self, s: Session, vector: str, version: EmbeddingVersionInfo, f: SearchFilters, pool: int):
        where, params = self._article_filters(f)
        rows = s.execute(text(f"""
            SELECT id, distance FROM (
                SELECT e.article_id AS id, e.embedding <=> CAST(:q AS vector) AS distance
                FROM article_embeddings e
                JOIN articles a ON a.id = e.article_id JOIN sources s ON s.id = a.source_id
                WHERE e.embedding_version_id = {int(version.id)} {where}
                ORDER BY e.embedding <=> CAST(:q AS vector)
                LIMIT :pool
            ) nn ORDER BY distance, id
        """), {**params, "q": vector, "pool": pool}).all()
        return [(r[0], 1.0 - float(r[1])) for r in rows]

    def _hydrate_articles(self, s: Session, ranked: list[Ranked]) -> list[dict]:
        if not ranked:
            return []
        ids = [r.id for r in ranked]
        rows = {r[0]: r for r in s.execute(text("""
            SELECT a.id, a.title, a.summary, a.url, a.published_at, s.id, s.name
            FROM articles a JOIN sources s ON s.id = a.source_id WHERE a.id IN :ids
        """).bindparams(bindparam("ids", expanding=True)), {"ids": ids})}
        brands: dict[uuid.UUID, list[dict]] = {}
        for article_id, brand_id, name in s.execute(text("""
            SELECT ab.article_id, b.id, b.name FROM article_brands ab JOIN brands b ON b.id = ab.brand_id
            WHERE ab.article_id IN :ids AND b.is_active ORDER BY b.name, b.id
        """).bindparams(bindparam("ids", expanding=True)), {"ids": ids}):
            brands.setdefault(article_id, []).append({"id": str(brand_id), "name": name})
        out = []
        for r in ranked:
            row = rows[r.id]
            out.append({"id": str(row[0]), "title": row[1], "summary": row[2], "url": row[3],
                        "published_at": row[4].isoformat() if row[4] else None,
                        "source": {"id": str(row[5]), "name": row[6]},
                        "linked_brands": brands.get(r.id, []), "scores": r.scores()})
        return out

    # --------------------------------------------------------------------------------------- brands
    @staticmethod
    def _exact_brand_ids(s: Session, query: str) -> list[uuid.UUID]:
        key = exact_key(query)
        if not key:
            return []
        return list(s.scalars(text("""
            SELECT b.id FROM brands b WHERE b.is_active AND (b.normalized_name = :key OR EXISTS (
                SELECT 1 FROM brand_aliases x WHERE x.brand_id = b.id AND x.normalized_alias = :key))
            ORDER BY b.id
        """), {"key": key}))

    @staticmethod
    def _brand_industry(f: SearchFilters) -> tuple[str, dict]:
        if not f.industry:
            return "", {}
        return (" AND EXISTS (SELECT 1 FROM brand_classifications fc JOIN brand_taxonomy_terms ft ON ft.id = fc.term_id "
                "WHERE fc.brand_id = b.id AND ft.classification_type = 'industry' AND ft.key = :f_industry)",
                {"f_industry": f.industry})

    def _keyword_brands(self, s: Session, query: str, f: SearchFilters, pool: int):
        key = exact_key(query)
        if not key:
            return []
        where, params = self._brand_industry(f)
        like = "%" + key.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        raw = query.strip().lower()
        raw_like = "%" + raw.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        rows = s.execute(text(f"""
            SELECT b.id,
                   CASE WHEN b.normalized_name = :key OR EXISTS (SELECT 1 FROM brand_aliases x WHERE x.brand_id = b.id
                                                                 AND x.normalized_alias = :key) THEN 3
                        WHEN b.normalized_name LIKE :like ESCAPE '\\' OR EXISTS (
                             SELECT 1 FROM brand_aliases x WHERE x.brand_id = b.id AND x.normalized_alias LIKE :like ESCAPE '\\')
                             THEN 2
                        WHEN b.canonical_domain LIKE :raw_like ESCAPE '\\' OR EXISTS (
                             SELECT 1 FROM brand_classifications c JOIN brand_taxonomy_terms t ON t.id = c.term_id
                             WHERE c.brand_id = b.id AND t.key = :raw) THEN 1
                        ELSE 0 END AS tier,
                   ts_rank_cd({BRAND_TSV}, websearch_to_tsquery('simple', :tsq)) AS score
            FROM brands b
            WHERE b.is_active {where}
              AND (b.normalized_name LIKE :like ESCAPE '\\'
                   OR EXISTS (SELECT 1 FROM brand_aliases x WHERE x.brand_id = b.id AND x.normalized_alias LIKE :like ESCAPE '\\')
                   OR b.canonical_domain LIKE :raw_like ESCAPE '\\'
                   OR EXISTS (SELECT 1 FROM brand_classifications c JOIN brand_taxonomy_terms t ON t.id = c.term_id
                              WHERE c.brand_id = b.id AND t.key = :raw)
                   OR {BRAND_TSV} @@ websearch_to_tsquery('simple', :tsq))
            ORDER BY tier DESC, score DESC, b.name, b.id
            LIMIT :pool
        """), {**params, "key": key, "like": like, "raw": raw, "raw_like": raw_like,
               "tsq": or_query(query) or key, "pool": pool}).all()
        return [(r[0], float(r[2]), r[1] == 3) for r in rows]

    def _semantic_brands(self, s: Session, vector: str, version: EmbeddingVersionInfo, f: SearchFilters, pool: int):
        where, params = self._brand_industry(f)
        rows = s.execute(text(f"""
            SELECT id, distance FROM (
                SELECT e.brand_id AS id, e.embedding <=> CAST(:q AS vector) AS distance
                FROM brand_embeddings e JOIN brands b ON b.id = e.brand_id
                WHERE e.embedding_version_id = {int(version.id)} AND b.is_active {where}
                ORDER BY e.embedding <=> CAST(:q AS vector) LIMIT :pool
            ) nn ORDER BY distance, id
        """), {**params, "q": vector, "pool": pool}).all()
        return [(r[0], 1.0 - float(r[1])) for r in rows]

    def _hydrate_brands(self, s: Session, ranked: list[Ranked]) -> list[dict]:
        if not ranked:
            return []
        ids = [r.id for r in ranked]
        rows = {r[0]: r for r in s.execute(text(
            "SELECT id, name, description, website FROM brands WHERE id IN :ids").bindparams(
            bindparam("ids", expanding=True)), {"ids": ids})}
        terms: dict[uuid.UUID, dict[str, list[dict]]] = {}
        for brand_id, ctype, key, label in s.execute(text("""
            SELECT bc.brand_id, t.classification_type, t.key, t.label FROM brand_classifications bc
            JOIN brand_taxonomy_terms t ON t.id = bc.term_id WHERE bc.brand_id IN :ids ORDER BY t.sort_order, t.key
        """).bindparams(bindparam("ids", expanding=True)), {"ids": ids}):
            terms.setdefault(brand_id, {}).setdefault(ctype, []).append({"key": key, "label": label})
        niches: dict[uuid.UUID, list[dict]] = {}
        for brand_id, nid, slug, name, method in s.execute(text("""
            SELECT bn.brand_id, n.id, n.slug, n.name, bn.assignment_method FROM brand_niches bn
            JOIN niches n ON n.id = bn.niche_id WHERE bn.brand_id IN :ids AND n.is_active ORDER BY n.name
        """).bindparams(bindparam("ids", expanding=True)), {"ids": ids}):
            niches.setdefault(brand_id, []).append({"id": str(nid), "slug": slug, "name": name,
                                                    "assignment_method": method})
        out = []
        for r in ranked:
            row = rows[r.id]
            t = terms.get(r.id, {})
            out.append({"id": str(row[0]), "name": row[1], "description": row[2], "website": row[3],
                        "industries": t.get("industry", []), "business_models": t.get("business_model", []),
                        "niches": niches.get(r.id, []), "scores": r.scores()})
        return out

    # --------------------------------------------------------------------------------------- niches
    def _keyword_niches(self, s: Session, query: str, f: SearchFilters, pool: int):
        key = exact_key(query)
        if not key:
            return []
        niches = s.execute(text("SELECT id, name, slug, keywords FROM niches WHERE is_active")).all()
        exact = {n[0] for n in niches if key in {normalize_name(n[1]), normalize_name(n[2].replace("-", " ")),
                                                  *(normalize_name(k) for k in n[3])}}
        partial = {n[0] for n in niches if n[0] not in exact and (
            key in normalize_name(n[1]) or any(key in normalize_name(k) for k in n[3]))}
        rows = s.execute(text(f"""
            SELECT n.id, ts_rank_cd({NICHE_TSV}, websearch_to_tsquery('simple', :tsq)) AS score
            FROM niches n WHERE n.is_active
        """), {"tsq": or_query(query) or key}).all()
        score = {r[0]: float(r[1]) for r in rows}
        tier = lambda nid: 2 if nid in exact else 1 if nid in partial else 0  # noqa: E731
        hits = [nid for nid in score if tier(nid) or score[nid] > 0]
        hits.sort(key=lambda nid: (-tier(nid), -score[nid], str(nid)))
        return [(nid, score[nid], nid in exact) for nid in hits][:pool]

    def _semantic_niches(self, s: Session, vector: str, version: EmbeddingVersionInfo, f: SearchFilters, pool: int):
        # Exact scan: the taxonomy is small (no approximate index on niche_embeddings).
        rows = s.execute(text(f"""
            SELECT e.niche_id, e.embedding <=> CAST(:q AS vector) AS distance
            FROM niche_embeddings e JOIN niches n ON n.id = e.niche_id
            WHERE e.embedding_version_id = {int(version.id)} AND n.is_active
            ORDER BY distance, e.niche_id LIMIT :pool
        """), {"q": vector, "pool": pool}).all()
        return [(r[0], 1.0 - float(r[1])) for r in rows]

    def _hydrate_niches(self, s: Session, ranked: list[Ranked]) -> list[dict]:
        if not ranked:
            return []
        rows = {r[0]: r for r in s.execute(text("""
            WITH RECURSIVE paths(id, path, depth) AS (
                SELECT id, ARRAY[name], 1 FROM niches WHERE parent_id IS NULL
                UNION ALL
                SELECT n.id, p.path || n.name, p.depth + 1 FROM niches n JOIN paths p ON n.parent_id = p.id
                WHERE p.depth < 20
            )
            SELECT n.id, n.name, n.slug, n.description, n.keywords, p2.id, p2.name, p2.slug, paths.path
            FROM niches n LEFT JOIN niches p2 ON p2.id = n.parent_id JOIN paths ON paths.id = n.id
            WHERE n.id IN :ids
        """).bindparams(bindparam("ids", expanding=True)), {"ids": [r.id for r in ranked]})}
        out = []
        for r in ranked:
            row = rows[r.id]
            out.append({"id": str(row[0]), "name": row[1], "slug": row[2], "description": row[3],
                        "keywords": list(row[4]),
                        "parent": {"id": str(row[5]), "name": row[6], "slug": row[7]} if row[5] else None,
                        "path": list(row[8]), "scores": r.scores()})
        return out
