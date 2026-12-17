"""Search service and GET /search: semantic, keyword, hybrid (RRF), filters, bounds, version compatibility,
fallback, API auth/validation/rate limits, HNSW vs exact, agent tools. SYNTHETIC fixtures only."""

import math
import random
import uuid
from datetime import UTC, datetime

import pytest
from sqlalchemy import text

from app.agents.schemas import SearchArticlesIn, SearchBrandsIn
from app.agents.tools import search_articles, search_brands
from app.db import get_sessionmaker
from app.embeddings.client import QueryEmbedding
from app.main import app
from app.processing.embeddings import vector_literal
from app.routers.search import get_search_service
from app.search.service import SearchConfig, SearchFilters, SemanticUnavailable, fuse
from tests.agent_helpers import agent_settings, tool_context
from tests.conftest import admin_headers, register_and_login
from tests.processing_helpers import BASE_TIME, HashingEmbeddingProvider, register_version
from tests.search_helpers import LocalQueryEmbedder, linked_brand_names, search_corpus, service


@pytest.fixture
def corpus():
    return search_corpus()


def titles(items):
    return [i["title"] for i in items]


def names(items):
    return [i["name"] for i in items]


# ------------------------------------------------------------------------------------------ semantic
def test_semantic_article_brand_and_niche_search(corpus):
    r = service().search("organic skincare serum", mode="semantic", limit=3)
    assert r.mode == "semantic" and r.semantic_available and r.version.key == "test-hashing"
    assert titles(r.articles)[0] == "Verdana Botanics launches organic face serum range"
    assert names(r.brands)[0] == "Verdana Botanics"
    assert r.niches[0]["slug"] in {"organic-skincare", "skincare"}
    top = r.articles[0]
    assert set(top) == {"id", "title", "summary", "url", "published_at", "source", "linked_brands", "scores"}
    assert top["source"]["name"] == "SYNTHETIC search fixture source"
    assert -1 <= top["scores"]["semantic_similarity"] <= 1 and top["scores"]["keyword_rank"] is None
    brand = r.brands[0]
    assert brand["industries"] == [{"key": "beauty_personal_care", "label": "Beauty and Personal Care"}]
    assert brand["business_models"][0]["key"] == "d2c" and brand["niches"][0]["slug"] == "organic-skincare"
    niche = next(n for n in r.niches if n["slug"] == "organic-skincare")
    assert niche["parent"]["slug"] == "skincare" and niche["path"] == ["Beauty and Personal Care", "Skincare", "Organic Skincare"]


def test_query_vectors_from_another_model_are_never_compared(corpus):
    class OtherModel(HashingEmbeddingProvider):
        model_revision = "other"

    other = LocalQueryEmbedder(OtherModel())
    with pytest.raises(SemanticUnavailable, match="does not match the active embedding version"):
        service(other).search("organic skincare", mode="semantic")
    r = service(other).search("organic skincare", mode="hybrid")
    assert r.mode == "keyword" and "does not match" in r.degraded_reason and r.articles


def test_only_vectors_of_the_active_version_are_searched(corpus):
    # a candidate version whose (identical) vectors exist must not change results; switching to it with no
    # vectors yields no semantic results at all
    register_version("empty-space", "test/hashing-bow-x", "r", active=True)

    class X(HashingEmbeddingProvider):
        model_name = "test/hashing-bow-x"
        model_revision = "r"

    r = service(LocalQueryEmbedder(X())).search("organic skincare", mode="semantic")
    assert r.articles == [] and r.brands == [] and r.niches == []


# ------------------------------------------------------------------------------------------- keyword
def test_keyword_search_uses_full_text_with_stemming(corpus):
    r = service().search("promotion", mode="keyword", types=("articles",))
    assert titles(r.articles) == ["Diwali sale brings festive discounts on skincare and headphones"]
    assert r.articles[0]["scores"]["keyword_score"] > 0 and r.articles[0]["scores"]["semantic_similarity"] is None


def test_exact_brand_name_and_alias_are_ranked_first(corpus):
    for query in ("Pixelcore", "pixelcore", "VERDANA"):
        r = service().search(query, mode="hybrid")
        assert r.brands[0]["scores"]["exact_match"] is True
    r = service().search("Verdana", mode="hybrid", types=("brands", "articles"))
    assert names(r.brands)[0] == "Verdana Botanics"
    assert titles(r.articles)[0] == "Verdana Botanics launches organic face serum range"
    assert r.articles[0]["scores"]["exact_match"] is True


def test_keyword_brand_search_by_industry_key_and_domain(corpus):
    assert names(service().search("fashion_apparel", mode="keyword", types=("brands",)).brands) == ["Threadloop", "Zivame"]
    assert names(service().search("fundwise.example", mode="keyword", types=("brands",)).brands) == ["Fundwise"]


def test_keyword_niche_search_matches_names_and_keywords_including_hindi(corpus):
    assert service().search("mobile gaming", mode="keyword", types=("niches",)).niches[0]["slug"] == "mobile-gaming"
    assert service().search("BGMI", mode="keyword", types=("niches",)).niches[0]["slug"] == "mobile-gaming"
    assert service().search("निवेश", mode="keyword", types=("niches",)).niches[0]["slug"] == "investing"


def test_keyword_search_needs_no_embedder(corpus):
    r = service(embedder=None).search("gaming headset", mode="keyword")
    assert titles(r.articles)[0].startswith("Pixelcore unveils")


# -------------------------------------------------------------------------------------------- hybrid
def test_rrf_fusion_rules():
    a, b, c, d = (uuid.UUID(int=i) for i in range(1, 5))
    keyword = [(a, 0.5, False), (b, 0.4, False), (d, None, True)]
    semantic = [(c, 0.9), (b, 0.8), (a, 0.1)]
    fused = fuse(keyword, semantic, "hybrid", 60)
    assert fused[0].id == d  # exact name matches first
    assert [r.id for r in fused[1:]] == [a, b, c]  # a: 1/61+1/63 = .032266 > b: 2/62 = .032258 > c: 1/61
    assert fused[2].rrf_score == pytest.approx(2 / 62)
    assert [r.id for r in fuse(keyword, semantic, "keyword", 60)] == [a, b, d]
    assert [r.id for r in fuse(keyword, semantic, "semantic", 60)] == [c, b, a]


def test_hybrid_combines_keyword_and_semantic_candidates(corpus):
    r = service().search("recycled hoodies", mode="hybrid", types=("articles",))
    top = r.articles[0]
    assert top["title"].startswith("Threadloop and Pixelcore")
    assert top["scores"]["keyword_rank"] == 1 and top["scores"]["semantic_rank"] == 1 and top["scores"]["rrf_score"]


def test_embedding_failure_falls_back_to_keyword_and_semantic_mode_fails(corpus):
    down = LocalQueryEmbedder(fail=True)
    r = service(down).search("gaming headset", mode="hybrid")
    assert (r.mode, r.semantic_available) == ("keyword", False) and "simulated outage" in r.degraded_reason
    assert titles(r.articles)[0].startswith("Pixelcore unveils")
    with pytest.raises(SemanticUnavailable):
        service(down).search("gaming headset", mode="semantic")


# ------------------------------------------------------------------------------------ filters, bounds
def test_article_results_list_every_linked_brand(corpus):
    r = service().search("recycled gaming merch", types=("articles",), limit=1)
    assert sorted(b["name"] for b in r.articles[0]["linked_brands"]) == ["Pixelcore", "Threadloop"]
    assert linked_brand_names(corpus["articles"]["collab"]) == ["Pixelcore", "Threadloop"]


def test_filters_dates_brand_source_industry_and_inactive_sources(corpus):
    svc = service()
    all_titles = titles(svc.search("organic serum skincare", types=("articles",), limit=20).articles)
    assert "Verdana Botanics organic serum review" not in all_titles  # inactive source excluded
    after = BASE_TIME.replace(day=BASE_TIME.day + 2)
    dated = svc.search("gaming", types=("articles",), limit=20, filters=SearchFilters(published_after=after))
    assert all(datetime.fromisoformat(a["published_at"]) >= after for a in dated.articles) and dated.articles
    by_brand = svc.search("gaming", types=("articles",), limit=20,
                          filters=SearchFilters(brand_id=corpus["brands"]["threadloop"]))
    assert titles(by_brand.articles) == ["Threadloop and Pixelcore team up on recycled gaming merch"]
    fashion = svc.search("gaming", types=("articles", "brands"), limit=20, filters=SearchFilters(industry="fashion_apparel"))
    assert titles(fashion.articles) == ["Threadloop and Pixelcore team up on recycled gaming merch"]
    assert set(names(fashion.brands)) <= {"Threadloop", "Zivame"}
    other_source = svc.search("gaming", types=("articles",), filters=SearchFilters(source_id=uuid.uuid4()))
    assert other_source.articles == []


def test_results_are_bounded_and_empty_results_are_fine(corpus):
    assert len(service().search("the", limit=50).niches) <= 20
    assert len(service().search("skincare", limit=2).niches) == 2
    r = service().search("zzqx", mode="keyword")
    assert (r.articles, r.brands, r.niches) == ([], [], [])


# ---------------------------------------------------------------------------------------------- API
@pytest.fixture
def api(corpus, make_client):
    embedder = LocalQueryEmbedder()
    app.dependency_overrides[get_search_service] = lambda: service(embedder)
    creator = make_client()
    register_and_login(creator, "searcher@example.com")
    yield creator, embedder
    app.dependency_overrides.pop(get_search_service, None)


def test_search_api_response_shape(api):
    creator, _ = api
    resp = creator.get("/search", params={"q": "organic skincare"})
    assert resp.status_code == 200
    body = resp.json()
    assert (body["mode"], body["requested_mode"], body["limit"], body["semantic_available"]) == ("hybrid", "hybrid", 5, True)
    assert body["embedding"] == {"version": "test-hashing", "model": "test/hashing-bow", "revision": "test-rev-1"}
    assert body["ranking"]["hybrid"] == "reciprocal_rank_fusion" and "not a probability" in body["ranking"]["note"]
    assert {"articles", "brands", "niches"} <= set(body) and body["articles"] and body["brands"] and body["niches"]
    assert "candidates" not in body and "discovery" not in str(body).lower()
    only = creator.get("/search", params={"q": "gaming", "type": "niches", "mode": "keyword"}).json()
    assert only["articles"] == [] and only["brands"] == [] and only["niches"]


def test_search_api_requires_authentication(api, client):
    assert client.get("/search", params={"q": "skincare"}).status_code == 401
    assert client.get("/search", params={"q": "skincare"}, headers=admin_headers()).status_code == 200


@pytest.mark.parametrize("params", [
    {"q": ""}, {"q": "   "}, {"q": "x" * 201}, {"q": "a", "mode": "fuzzy"}, {"q": "a", "type": "creators"},
    {"q": "a", "limit": 0}, {"q": "a", "limit": 21}, {"q": "a", "industry": "not_an_industry"},
    {"q": "a", "published_after": "2026-12-10", "published_before": "2026-12-01"}, {"q": "a", "brand_id": "nope"},
    {"q": "a", "status": "pending_review"},
])
def test_search_api_validation(api, params):
    creator, _ = api
    assert creator.get("/search", params=params).status_code == 422


def test_search_api_filters(api):
    creator, _ = api
    body = creator.get("/search", params={"q": "gaming", "type": "articles", "industry": "fashion_apparel",
                                         "published_after": "2026-12-10", "published_before": "2026-12-31"}).json()
    assert titles(body["articles"]) == ["Threadloop and Pixelcore team up on recycled gaming merch"]


def test_search_api_degrades_to_keyword_and_semantic_mode_returns_503(api):
    creator, embedder = api
    embedder.fail = True
    body = creator.get("/search", params={"q": "gaming headset"}).json()
    assert (body["mode"], body["semantic_available"]) == ("keyword", False) and body["articles"]
    assert creator.get("/search", params={"q": "gaming headset", "mode": "semantic"}).status_code == 503


def test_search_api_rate_limit(api, monkeypatch):
    from app.config import Settings, get_settings

    creator, _ = api
    base = get_settings()
    app.dependency_overrides[get_settings] = lambda: Settings(**(base.model_dump() | {"search_rate_limit_max": 2}))
    try:
        codes = [creator.get("/search", params={"q": "skincare", "mode": "keyword"}).status_code for _ in range(3)]
    finally:
        app.dependency_overrides.pop(get_settings, None)
    assert codes == [200, 200, 429]


# ------------------------------------------------------------------------------------- HNSW vs exact
def _clustered_vectors(n: int, dims: int = 384, clusters: int = 20, seed: int = 7) -> list[list[float]]:
    rng = random.Random(seed)
    centers = [[rng.gauss(0, 1) for _ in range(dims)] for _ in range(clusters)]
    out = []
    for i in range(n):
        c = centers[i % clusters]
        v = [x + rng.gauss(0, 0.6) for x in c]
        norm = math.sqrt(sum(x * x for x in v))
        out.append([x / norm for x in v])
    return out


def test_hnsw_index_is_used_for_the_multilingual_version_and_matches_exact_search():
    """Version 2 owns the partial HNSW index. A synthetic 'model' with version 2's identity and random
    clustered vectors (no text) checks plan usage and approximate recall against exact search."""
    with get_sessionmaker()() as s, s.begin():
        v2 = s.execute(text("SELECT model_name, model_revision FROM embedding_versions WHERE id = 2")).one()
        s.execute(text("UPDATE embedding_versions SET status = 'retired' WHERE status = 'active'"))
        s.execute(text("UPDATE embedding_versions SET status = 'active', activated_at = now(), "
                       "duplicate_similarity_threshold = 0.9, event_similarity_threshold = 0.7 WHERE id = 2"))
        src = s.execute(text("INSERT INTO sources (id, name, homepage_url, source_type, source_url, normalized_source_url, "
                             "language, origin) VALUES (gen_random_uuid(), 'SYNTHETIC hnsw', 'https://news.example.com/', "
                             "'rss', 'https://fixtures.example.com/hnsw.xml', 'fixtures.example.com/hnsw.xml', 'en', "
                             "'manual') RETURNING id")).scalar_one()
        vectors = _clustered_vectors(600)
        for i, vec in enumerate(vectors):
            aid = uuid.uuid4()
            s.execute(text("INSERT INTO articles (id, source_id, title, url, normalized_url, content_hash, fetched_at, "
                           "published_at, processing_status) VALUES (:id, :s, :t, :u, :u, :h, now(), now(), 'completed')"),
                      {"id": aid, "s": src, "t": f"synthetic {i}", "u": f"https://fixtures.example.com/h/{i}", "h": "0" * 64})
            s.execute(text("INSERT INTO article_embeddings (id, article_id, model_name, model_revision, dimensions, embedding, "
                           "input_hash, embedding_version_id, pipeline_version) VALUES (gen_random_uuid(), :a, :m, :r, 384, "
                           "CAST(:v AS vector), :h, 2, 'a1')"),
                      {"a": aid, "m": v2[0], "r": v2[1], "v": vector_literal(vec), "h": "0" * 64})
        s.execute(text("ANALYZE article_embeddings"))

    queries = _clustered_vectors(20, seed=99)

    class Fixed:
        def __init__(self, vec):
            self.vec = vec

        def embed_query(self, _q):
            return QueryEmbedding(self.vec, v2[0], v2[1])

    with get_sessionmaker()() as s:
        s.execute(text("SET enable_sort = off"))
        plan = "\n".join(r[0] for r in s.execute(text(
            "EXPLAIN SELECT article_id FROM article_embeddings WHERE embedding_version_id = 2 "
            "ORDER BY embedding <=> CAST(:q AS vector) LIMIT 10"), {"q": vector_literal(queries[0])}))
    assert "ix_article_embeddings_hnsw_v2" in plan
    recalls = []
    for q in queries:
        svc = service(Fixed(q), config=SearchConfig(hnsw_ef_search=64))
        approx = {a["id"] for a in svc.search("x", mode="semantic", types=("articles",), limit=10,
                                              vector_scan="index").articles}
        exact = {a["id"] for a in svc.search("x", mode="semantic", types=("articles",), limit=10,
                                             vector_scan="exact").articles}
        assert len(exact) == 10
        recalls.append(len(approx & exact) / 10)
    assert sum(recalls) / len(recalls) >= 0.9


# ------------------------------------------------------------------------------------- agent tools
def test_agent_tools_use_the_search_service(corpus):
    ctx = tool_context(agent_settings())
    ctx.query_embedder = LocalQueryEmbedder()
    out = search_articles(ctx, SearchArticlesIn(query="recycled hoodies", limit=3))
    assert out.result["search_mode"] == "hybrid" and out.evidence_refs[0] == "A1"
    first = out.result["articles"][0]
    assert first["untrusted_title"].startswith("Threadloop and Pixelcore") and first["match"] in ("keyword", "exact_name")
    brands = search_brands(ctx, SearchBrandsIn(query="verdana", limit=3))
    assert brands.result["brands"][0]["name"] == "Verdana Botanics" and brands.result["brands"][0]["match"] == "exact_name"
    assert corpus["brands"]["verdana"] in ctx.ledger.seen_brand_ids
    ctx.query_embedder = LocalQueryEmbedder(fail=True)
    degraded = search_articles(ctx, SearchArticlesIn(query="gaming headset", limit=2))
    assert degraded.result["search_mode"] == "keyword" and degraded.result["semantic_search"] == "unavailable"


