"""Integration test with the REAL local models (all-MiniLM-L6-v2 @ pinned revision, spaCy
en_core_web_sm). Opt-in: needs the processor dependencies and cached weights, so it is skipped
in the default suite and in CI.

    docker compose exec article-processor env RUN_MODEL_TESTS=1 pytest -v tests/test_processing_models.py

Runs offline (HF_HUB_OFFLINE=1): the weights must already be in HF_HOME (the worker's first start
downloads them). All articles and brands are SYNTHETIC fixtures in the isolated _test database.
"""

import os

import pytest

if os.environ.get("RUN_MODEL_TESTS") != "1":
    pytest.skip("set RUN_MODEL_TESTS=1 to run the real-model integration test", allow_module_level=True)
os.environ["HF_HUB_OFFLINE"] = "1"  # must be set before huggingface_hub is imported
pytest.importorskip("sentence_transformers")
pytest.importorskip("en_core_web_sm")

from sqlalchemy import text  # noqa: E402

from app.db import get_sessionmaker  # noqa: E402
from app.processing.config import DEFAULT_EMBEDDING_MODEL, DEFAULT_EMBEDDING_MODEL_REVISION  # noqa: E402
from app.processing.embeddings import SentenceTransformerProvider, build_input  # noqa: E402
from app.processing.entities import EntityExtractor  # noqa: E402
from app.processing.service import ArticleProcessor  # noqa: E402
from tests.processing_helpers import add_article, add_brand, fixture_source, settings  # noqa: E402

ARTICLES = {  # SYNTHETIC fixtures: invented text, not real announcements
    "launch_a": ("Mamaearth launches new vitamin C sunscreen range for summer",
                 "Mamaearth launched a vitamin C sunscreen range priced for summer buyers across India", 0),
    "syndicated": ("Mamaearth launches a new vitamin C sunscreen range for summer",
                   "Mamaearth launched a vitamin C sunscreen range priced for summer buyers across India.  (PTI)", 2),
    "launch_b": ("Mamaearth unveils vitamin C sunscreen range ahead of summer",
                 "The vitamin C sunscreen range from Mamaearth targets summer buyers across India", 5),
    "earnings": ("Mamaearth parent reports quarterly profit growth",
                 "Quarterly revenue rose on strong offline distribution and lower marketing costs", 6),
    "multi": ("boAt and Zivame partner with Flipkart for a festive sale",
              "Honasa Consumer, parent of Mamaearth, also joins the Flipkart event", 8),
    "generic": ("Boat capsizes near Kochi; fishermen rescued", "A fishing boat overturned in rough sea", 9),
}


@pytest.fixture(scope="module")
def models():
    embedder = SentenceTransformerProvider(DEFAULT_EMBEDDING_MODEL, DEFAULT_EMBEDDING_MODEL_REVISION)
    return embedder, EntityExtractor.load("en_core_web_sm")


def test_real_models_dimensions_and_input_limit(models):
    embedder, _ = models
    assert embedder.dimensions == 384 and embedder.max_input_tokens == 254
    built = build_input(embedder, "Mamaearth launches sunscreen", "word " * 2000)
    assert built.truncated and embedder.count_tokens(built.text) <= 252


def test_real_pipeline_on_synthetic_fixtures(models):
    embedder, extractor = models
    mama = add_brand("Mamaearth", ["Mama Earth"], domain="mamaearth.in")
    boat = add_brand("boAt", ["boAt Lifestyle"], domain="boat-lifestyle.com")
    ziv = add_brand("Zivame", domain="zivame.com")
    src1, src2 = fixture_source(), fixture_source()
    ids = {k: add_article(src1 if i % 2 else src2, t, s, hours=h) for i, (k, (t, s, h)) in enumerate(ARTICLES.items())}
    processor = ArticleProcessor(get_sessionmaker(), settings(event_similarity_threshold=0.75), embedder, extractor)

    def snapshot(s):
        return {t: s.execute(text(f"SELECT count(*) FROM {t}")).scalar() for t in  # noqa: S608
                ("article_embeddings", "article_duplicate_links", "article_entities", "article_brands", "events",
                 "event_articles")}

    assert processor.run_cycle().total("completed") == len(ARTICLES)
    with get_sessionmaker()() as s:
        dup = s.execute(text("SELECT article_id, related_article_id, match_type, similarity_score "
                             "FROM article_duplicate_links")).all()
        assert [(r[0], r[1], r[2]) for r in dup] == [(ids["syndicated"], ids["launch_a"], "semantic_candidate")]
        assert dup[0][3] >= 0.95
        links = {(r[0], r[1]) for r in s.execute(text("SELECT article_id, brand_id FROM article_brands"))}
        assert {(ids["multi"], boat), (ids["multi"], ziv), (ids["multi"], mama)} <= links
        assert not any(a == ids["generic"] for a, _ in links)  # "Boat"/"boat" is not boAt
        orgs = {r[0] for r in s.execute(text("SELECT name FROM article_entities WHERE extraction_method = 'spacy_ner' "
                                             "AND entity_type = 'organization' AND resolution = 'unresolved'"))}
        assert {"Flipkart", "Honasa Consumer"} <= orgs
        [(event_id, name, rep)] = s.execute(text("SELECT id, name, representative_article_id FROM events")).all()
        members = {r[0] for r in s.execute(text("SELECT article_id FROM event_articles WHERE event_id = :e"),
                                           {"e": event_id})}
        assert rep == ids["launch_a"] and name == ARTICLES["launch_a"][0]
        assert {ids["launch_a"], ids["syndicated"], ids["launch_b"]} <= members
        assert ids["earnings"] not in members
        first = snapshot(s)
        s.execute(text("UPDATE articles SET processing_status = 'pending'"))
        s.commit()
    processor.run_cycle()
    with get_sessionmaker()() as s:
        assert snapshot(s) == first
