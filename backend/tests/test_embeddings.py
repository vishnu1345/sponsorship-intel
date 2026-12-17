"""Embedding versions: inputs, backfill (idempotent, bounded, failure-safe), stale detection, coverage,
activation rules, processor switching, purge, query-embedding server and client."""

import json
import threading


import httpx
import pytest
from sqlalchemy import text

from app.db import get_sessionmaker
from app.embeddings import jobs
from app.embeddings.client import HttpQueryEmbedder, QueryEmbeddingUnavailable
from app.embeddings.inputs import brand_inputs, niche_inputs
from app.embeddings.server import ProviderHolder, QueryEmbeddingServer
from app.embeddings.versions import VersionError, get_active, get_by_key, register
from app.processing.service import VersionChanged  # noqa: F401  (documented behaviour, exercised below)
from app.seed import run_seed
from app.workers import article_processor
from tests.processing_helpers import (
    FailingEmbeddingProvider,
    HashingEmbeddingProvider,
    add_article,
    fixture_source,
    make_extractor,
    make_processor,
    register_version,
    settings,
)
from tests.search_helpers import add_registry_brand


class CandidateModel(HashingEmbeddingProvider):
    """A second deterministic 'model' (different vector space: different hashing salt)."""
    model_name = "test/hashing-candidate"
    model_revision = "cand-rev-1"

    def embed(self, texts):
        return super().embed([f"salt {t}" for t in texts])


def _sessions():
    return get_sessionmaker()


def _version(key):
    with _sessions()() as s:
        return get_by_key(s, key)


def _candidate():
    register_version("candidate", CandidateModel.model_name, CandidateModel.model_revision, duplicate=None, event=None)
    return _version("candidate")


def _processed_articles(n=3):
    src = fixture_source()
    ids = [add_article(src, f"Synthetic article number {i} about skincare", f"Summary {i}", hours=i) for i in range(n)]
    make_processor().run_cycle()
    return ids


def _count(sql, **params):
    with _sessions()() as s:
        return s.execute(text(sql), params).scalar_one()


# ------------------------------------------------------------------------------------------- inputs
def test_brand_input_uses_curated_fields_only_and_handles_missing_description():
    with _sessions()() as s:
        run_seed(s)
    add_registry_brand("Verdana Botanics", description="Plant-based organic skincare.", industries=["beauty_personal_care"],
                       business_models=["d2c"], aliases=["Verdana"], niches=["organic-skincare"])
    add_registry_brand("Fundwise", description=None, industries=["finance_fintech"])
    with _sessions()() as s:
        texts = {i.text.split(".")[0]: i.text for i in brand_inputs(s)}
    assert texts["Brand: Verdana Botanics"] == (
        "Brand: Verdana Botanics. Also known as: Verdana. Industry: Beauty and Personal Care. "
        "Business model: direct-to-consumer. Niches: Organic Skincare. Description: Plant-based organic skincare.")
    assert "Description" not in texts["Brand: Fundwise"] and "Industry:" in texts["Brand: Fundwise"]


def test_niche_input_includes_taxonomy_path_description_and_keywords():
    with _sessions()() as s:
        run_seed(s)
        organic = next(i for i in niche_inputs(s) if i.text.startswith("Beauty and Personal Care > Skincare > Organic"))
    assert "Related terms: organic" in organic.text and "plant-based" in organic.text


# ----------------------------------------------------------------------------------------- backfill
def test_article_backfill_embeds_completed_articles_with_metadata_and_is_idempotent():
    ids = _processed_articles(3)
    pending = add_article(fixture_source(), "Not processed yet", None)
    version = _candidate()
    report = jobs.backfill_articles(_sessions(), CandidateModel(), version, batch_size=2)
    assert (report.total, report.embedded, report.failed, report.batches) == (3, 3, 0, 2)
    with _sessions()() as s:
        rows = s.execute(text("SELECT article_id, model_name, model_revision, dimensions, pipeline_version, "
                              "input_hash, vector_dims(embedding) FROM article_embeddings WHERE embedding_version_id = :v"),
                         {"v": version.id}).all()
    assert {r[0] for r in rows} == set(ids) and pending not in {r[0] for r in rows}
    assert {(r[1], r[2], r[3], r[4], r[6]) for r in rows} == {(CandidateModel.model_name, "cand-rev-1", 384, "a1", 384)}
    assert all(len(r[5]) == 64 for r in rows)
    # the active version's embeddings are untouched
    assert _count("SELECT count(*) FROM article_embeddings WHERE embedding_version_id = 50") == 3
    again = jobs.backfill_articles(_sessions(), CandidateModel(), version)
    assert (again.total, again.embedded) == (0, 0)
    rebuilt = jobs.backfill_articles(_sessions(), CandidateModel(), version, rebuild=True)
    assert (rebuilt.total, rebuilt.embedded) == (3, 3)


def test_backfill_refuses_a_provider_of_another_version():
    version = _candidate()
    with pytest.raises(VersionError):
        jobs.backfill_articles(_sessions(), HashingEmbeddingProvider(), version)


def test_failed_backfill_keeps_existing_embeddings_and_retries_are_bounded():
    _processed_articles(2)
    version = _candidate()
    jobs.backfill_articles(_sessions(), CandidateModel(), version)
    before = _count("SELECT count(*) FROM article_embeddings")

    class Broken(CandidateModel):
        calls = 0

        def embed(self, texts):
            Broken.calls += 1
            raise RuntimeError("simulated model failure")

    sleeps = []
    report = jobs.backfill_articles(_sessions(), Broken(), version, rebuild=True, retries=2, sleep=sleeps.append)
    assert (report.failed, report.embedded) == (2, 0) and Broken.calls == 3 and sleeps == [1, 2]
    assert _count("SELECT count(*) FROM article_embeddings") == before


def test_transient_failure_is_retried_then_succeeds():
    _processed_articles(1)
    version = _candidate()

    class Flaky(CandidateModel):
        failures = 1

        def embed(self, texts):
            if Flaky.failures:
                Flaky.failures -= 1
                raise RuntimeError("transient")
            return super().embed(texts)

    report = jobs.backfill_articles(_sessions(), Flaky(), version, sleep=lambda _: None)
    assert (report.embedded, report.failed) == (1, 0)


def test_brand_and_niche_embeddings_become_stale_when_relevant_fields_change():
    with _sessions()() as s:
        run_seed(s)
    brand = add_registry_brand("Pixelcore", description="Gaming headsets.", industries=["consumer_electronics"])
    sessions, provider = _sessions(), HashingEmbeddingProvider()
    with sessions() as s:
        version = get_active(s)
    for kind in ("brands", "niches"):
        jobs.backfill_entities(sessions, provider, version, kind)
    with sessions() as s:
        assert all(c.complete for c in jobs.coverage(s, version) if c.kind != "articles")
        s.execute(text("UPDATE brands SET description = 'Gaming headsets and controllers.' WHERE id = :b"), {"b": brand})
        s.execute(text("UPDATE niches SET keywords = keywords || ARRAY['handheld'] WHERE slug = 'mobile-gaming'"))
        s.commit()
        cov = {c.kind: c for c in jobs.coverage(s, version)}
    assert (cov["brands"].stale, cov["niches"].stale) == (1, 1)
    assert jobs.backfill_entities(sessions, provider, version, "brands").embedded == 1
    with sessions() as s:
        stored = s.execute(text("SELECT input_text FROM brand_embeddings WHERE brand_id = :b"), {"b": brand}).scalar_one()
    assert "controllers" in stored


def test_processor_cycle_refreshes_stale_registry_embeddings_of_the_active_version():
    with _sessions()() as s:
        run_seed(s)
    processor = make_processor(refresh_entity_embeddings=True)
    processor.run_cycle()
    assert _count("SELECT count(*) FROM niche_embeddings WHERE embedding_version_id = 50") == 28
    assert _count("SELECT count(*) FROM brand_embeddings WHERE embedding_version_id = 50") == 3


# ---------------------------------------------------------------------------------------- activation
def test_activation_requires_full_coverage_and_explicit_thresholds_then_retires_previous():
    _processed_articles(2)
    with _sessions()() as s:
        run_seed(s)
    version = _candidate()
    sessions, provider = _sessions(), CandidateModel()
    with pytest.raises(VersionError, match="no calibrated thresholds"):
        jobs.activate(sessions, "candidate")
    with pytest.raises(VersionError, match="coverage incomplete"):
        jobs.activate(sessions, "candidate", duplicate_threshold=0.9, event_threshold=0.7)
    for kind in ("articles", "brands", "niches"):
        if kind == "articles":
            jobs.backfill_articles(sessions, provider, version)
        else:
            jobs.backfill_entities(sessions, provider, version, kind)
    result = jobs.activate(sessions, "candidate", duplicate_threshold=0.9, event_threshold=0.7)  # refusals stored nothing
    assert (result.activated, result.retired) == ("candidate", "test-hashing")
    with sessions() as s:
        active = get_active(s)
        old = get_by_key(s, "test-hashing")
    assert (active.key, active.duplicate_similarity_threshold, active.event_similarity_threshold) == ("candidate", 0.9, 0.7)
    assert old.status == "retired"
    assert _count("SELECT count(*) FROM article_embeddings WHERE embedding_version_id = 50") == 2  # kept for rollback
    with pytest.raises(VersionError, match="already active"):
        jobs.activate(sessions, "candidate")


def test_processor_of_a_retired_version_releases_articles_and_the_worker_reloads():
    _processed_articles(1)
    old_processor = make_processor()
    register_version("candidate", CandidateModel.model_name, CandidateModel.model_revision, active=True)
    article = add_article(fixture_source(), "Article arriving after the switch", None, hours=50)
    result = old_processor.run_cycle()
    assert result.version_changed and result.total("completed") == 0
    assert _count("SELECT count(*) FROM articles WHERE processing_status = 'pending' AND id = :a", a=article) == 1
    loaded = []

    def loader(_settings, version):
        loaded.append(version.key)
        return (CandidateModel() if version.key == "candidate" else HashingEmbeddingProvider()), make_extractor()

    assert article_processor.run(settings(), once=True, stop=threading.Event(), model_loader=loader) == 0
    assert loaded == ["candidate"]
    assert _count("SELECT embedding_version_id FROM article_embeddings WHERE article_id = :a", a=article) == \
        _version("candidate").id


def test_worker_exits_1_without_an_active_version():
    with _sessions()() as s, s.begin():
        s.execute(text("UPDATE embedding_versions SET status = 'retired' WHERE status = 'active'"))
    assert article_processor.run(settings(), once=True, stop=threading.Event(),
                                 model_loader=lambda *_: pytest.fail("must not load")) == 1


def test_register_checks_dimensions_and_uniqueness():
    with _sessions()() as s:
        with pytest.raises(VersionError, match="dimensions"):
            register(s, key="wide", model_name="m/wide", model_revision="r", dimensions=768)
        with pytest.raises(VersionError, match="already registered"):
            register(s, key="test-hashing", model_name="x", model_revision="y", dimensions=384)
        v = register(s, key="new-model", model_name="m/new", model_revision="r1", dimensions=384)
        assert v.status == "candidate"


def test_only_one_active_version_and_active_needs_thresholds():
    with _sessions()() as s:
        with pytest.raises(Exception):
            s.execute(text("UPDATE embedding_versions SET status = 'active', activated_at = now(), "
                           "duplicate_similarity_threshold = 0.9, event_similarity_threshold = 0.7 WHERE id = 2"))
        s.rollback()
        with pytest.raises(Exception):
            s.execute(text("UPDATE embedding_versions SET duplicate_similarity_threshold = NULL WHERE id = 50"))
        s.rollback()


def test_purge_only_deletes_vectors_of_a_retired_version():
    _processed_articles(2)
    with pytest.raises(VersionError):
        jobs.purge(_sessions(), "test-hashing")  # active
    register_version("candidate", CandidateModel.model_name, CandidateModel.model_revision, active=True)
    counts = jobs.purge(_sessions(), "test-hashing")
    assert counts["article_embeddings"] == 2
    assert _count("SELECT count(*) FROM article_embeddings") == 0


# ------------------------------------------------------------------------------- query-embedding server
@pytest.fixture
def server():
    holder = ProviderHolder()
    srv = QueryEmbeddingServer(("127.0.0.1", 0), holder, concurrency=1, wait_seconds=0.1)
    srv.start_background()
    yield srv, holder, f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()
    srv.server_close()


def test_query_embedding_server_and_client_round_trip(server):
    srv, holder, url = server
    client = HttpQueryEmbedder(url, timeout=2)
    with pytest.raises(QueryEmbeddingUnavailable, match="503"):
        client.embed_query("organic skincare")  # no model loaded yet
    holder.provider = HashingEmbeddingProvider()
    emb = client.embed_query("organic skincare")
    assert (emb.model_name, emb.model_revision, len(emb.vector)) == ("test/hashing-bow", "test-rev-1", 384)
    assert emb.vector == pytest.approx(HashingEmbeddingProvider().embed(["organic skincare"])[0])
    assert httpx.get(f"{url}/health").json()["status"] == "ok"
    for body in ({"text": ""}, {"text": "x" * 501}, {"q": "x"}, {"text": 5}):
        assert httpx.post(f"{url}/embed", content=json.dumps(body)).status_code == 400
    assert httpx.post(f"{url}/embed", content="x" * 5000).status_code == 413
    client.close()


def test_client_reports_unreachable_service_as_unavailable():
    client = HttpQueryEmbedder("http://127.0.0.1:9", timeout=0.5)
    with pytest.raises(QueryEmbeddingUnavailable, match="unreachable"):
        client.embed_query("anything")


def test_failing_provider_returns_500_not_a_vector(server):
    _, holder, url = server
    holder.provider = FailingEmbeddingProvider()
    assert httpx.post(f"{url}/embed", json={"text": "x"}).status_code == 500




def test_document_embedding_endpoint_round_trip(server):
    """Phase 9: /embed-documents (creator/event embeddings for the matching worker)."""
    from app.embeddings.client import HttpDocumentEmbedder

    _, holder, url = server
    client = HttpDocumentEmbedder(url, timeout=2)
    with pytest.raises(QueryEmbeddingUnavailable, match="503"):
        client.embed_documents(["Creator content: Beauty"])
    holder.provider = HashingEmbeddingProvider(max_input_tokens=3)
    out = client.embed_documents(["one two", "one two three four five"])
    assert (out.model_name, len(out.vectors), out.truncated) == ("test/hashing-bow", 2, [False, True])
    assert out.vectors[0] == pytest.approx(HashingEmbeddingProvider().embed(["one two"])[0])
    for body in ({"texts": []}, {"texts": [""]}, {"texts": ["x"] * 17}, {"texts": ["x" * 2001]}, {"text": "x"}):
        assert httpx.post(f"{url}/embed-documents", json=body).status_code == 400
    assert httpx.post(f"{url}/embed-documents", content="x" * (128 * 1024 + 1)).status_code == 413
    client.close()
