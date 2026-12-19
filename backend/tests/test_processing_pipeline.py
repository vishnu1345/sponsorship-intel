"""Article processing against the isolated test database (pgvector). Deterministic: hashing
embedder + blank spaCy pipeline (processing_helpers). All articles and brands are SYNTHETIC."""

import threading
from datetime import timedelta

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from app.crawler.normalize import ArticleCandidate
from app.crawler.store import insert_articles
from app.processing import service as service_module
from app.processing.embeddings import build_input
from app.processing.service import ClaimLost
from tests.processing_helpers import (
    register_version,
    BASE_TIME,
    FailingEmbeddingProvider,
    HashingEmbeddingProvider,
    add_article,
    add_brand,
    fixture_source,
    make_processor,
    session,
)


def q(sql: str, **params):
    with session()() as s:
        return s.execute(text(sql), params).all()


def scalar(sql: str, **params):
    with session()() as s:
        return s.execute(text(sql), params).scalar()


def cosine(p, a: str, b: str) -> float:
    va, vb = p.embed([a, b])
    return sum(x * y for x, y in zip(va, vb, strict=True))


LAUNCH_A = ("Mamaearth launches new vitamin C sunscreen range for summer",
            "Mamaearth launched a vitamin C sunscreen range priced for summer buyers across India")
LAUNCH_B = ("Mamaearth unveils vitamin C sunscreen range ahead of summer",
            "The vitamin C sunscreen range from Mamaearth targets summer buyers across India")
EARNINGS = ("Mamaearth parent reports quarterly profit growth",
            "Quarterly revenue rose on strong offline distribution and lower marketing costs")


# --- status, embeddings, metadata -------------------------------------------------------------
def test_crawler_inserted_articles_start_pending_and_are_independent():
    src = fixture_source()
    with session()() as s:
        counts = insert_articles(s, src, [ArticleCandidate(
            title="Synthetic crawler article", summary=None, url="https://fixtures.example.com/c1",
            normalized_url="https://fixtures.example.com/c1", external_id=None, published_at=None,
            content_hash="0" * 64)], BASE_TIME)
        s.commit()
    assert counts.inserted == 1
    assert q("SELECT processing_status, processing_attempts, processed_at FROM articles") == [("pending", 0, None)]


def test_embeddings_stored_with_metadata_and_status_completed():
    src = fixture_source()
    a = add_article(src, *LAUNCH_A)
    p = make_processor()
    result = p.run_cycle()
    assert result.total("completed") == 1 and result.total("embeddings") == 1
    row = q("""SELECT e.model_name, e.model_revision, e.dimensions, vector_dims(e.embedding), e.input_hash,
                      e.created_at IS NOT NULL, round((e.embedding <=> e.embedding)::numeric, 6)
               FROM article_embeddings e WHERE e.article_id = :a""", a=a)[0]
    emb = p.embedder
    assert row[:4] == (emb.model_name, emb.model_revision, 384, 384)
    assert row[4] == build_input(emb, *LAUNCH_A).input_hash and row[5] and row[6] == 0
    status = q("""SELECT processing_status, processing_attempts, processed_at IS NOT NULL, processing_error,
                         processing_version, normalized_title FROM articles WHERE id = :a""", a=a)[0]
    assert status[:4] == ("completed", 1, True, None)
    assert status[4] == p.version and "test/hashing-bow@test-rev-1" in status[4]
    assert status[5] == "mamaearth launches new vitamin c sunscreen range for summer"


def test_missing_and_empty_summaries_are_processed():
    src = fixture_source()
    add_article(src, "Title only article about markets", None)
    add_article(src, "Another title with empty summary", "")
    assert make_processor().run_cycle().total("completed") == 2
    assert scalar("SELECT count(*) FROM article_embeddings") == 2


def test_long_input_is_truncated_consistently():
    src = fixture_source()
    long_summary = " ".join(f"token{i}" for i in range(400))
    a = add_article(src, "Long article title here", long_summary[:1990])
    emb = HashingEmbeddingProvider(max_input_tokens=32)
    result = make_processor(embedder=emb).run_cycle()
    assert result.total("truncated_inputs") == 1
    embedded = emb.calls[0][0]
    assert embedded.startswith("Long article title here\n") and emb.count_tokens(embedded) <= 30
    assert scalar("SELECT input_hash FROM article_embeddings WHERE article_id = :a", a=a) == \
        build_input(emb, "Long article title here", long_summary[:1990]).input_hash


# --- duplicates -------------------------------------------------------------------------------
def links():
    return q("SELECT article_id, related_article_id, match_type, similarity_score FROM article_duplicate_links")


def test_exact_content_duplicate_is_linked_and_both_articles_kept():
    src1, src2 = fixture_source(), fixture_source()
    first = add_article(src1, *LAUNCH_A, hours=0)
    second = add_article(src2, *LAUNCH_A, hours=5)
    make_processor().run_cycle()
    assert [(r[0], r[1], r[2], round(r[3], 6)) for r in links()] == [(second, first, "exact_content", 1.0)]
    assert scalar("SELECT count(*) FROM articles") == 2  # nothing deleted or merged


def test_exact_title_with_different_summary():
    src = fixture_source()
    a = add_article(src, "Reserve Bank keeps repo rate unchanged at 6.5 percent", "Policy statement text one")
    b = add_article(src, "Reserve Bank keeps repo rate unchanged at 6.5 percent", "Completely different body",
                    hours=2)
    make_processor().run_cycle()
    assert [(r[0], r[1], r[2]) for r in links()] == [(b, a, "exact_title")]


def test_short_generic_titles_are_not_exact_title_duplicates():
    src = fixture_source()
    add_article(src, "Market update", "Sensex gains on bank stocks and IT")
    add_article(src, "Market update", "Rupee weakens as crude oil climbs", hours=3)
    make_processor().run_cycle()
    assert links() == []


def test_semantic_candidate_above_threshold():
    words = " ".join(f"w{i}" for i in range(24))
    p = HashingEmbeddingProvider()
    near = words + " extra"
    assert 0.95 <= cosine(p, words, near) < 0.999
    src = fixture_source()
    a = add_article(src, words, None)
    b = add_article(src, near, None, hours=1)
    make_processor().run_cycle()
    [(art, rel, kind, score)] = links()
    assert (art, rel, kind) == (b, a, "semantic_candidate") and 0.95 <= score < 1


def test_distinct_articles_and_out_of_window_duplicates_not_linked():
    src = fixture_source()
    add_article(src, *LAUNCH_A, hours=0)
    add_article(src, *EARNINGS, hours=1)
    add_article(src, *LAUNCH_A[:1], "later reprint", hours=200)  # same title, 200 h later
    make_processor().run_cycle()
    assert links() == []
    assert scalar("SELECT count(*) FROM articles WHERE processing_status = 'completed'") == 3


def test_unpublished_articles_fall_back_to_fetched_at():
    src = fixture_source()
    add_article(src, *LAUNCH_A, published=False)
    add_article(src, *LAUNCH_A, hours=1, published=False)
    make_processor().run_cycle()
    assert [r[2] for r in links()] == ["exact_content"]


def test_embeddings_from_different_models_are_never_compared():
    src = fixture_source()
    add_article(src, *LAUNCH_A)
    make_processor().run_cycle()

    class OtherModel(HashingEmbeddingProvider):
        model_revision = "test-rev-2"

    register_version("test-other", OtherModel.model_name, OtherModel.model_revision, active=True)
    add_article(src, *LAUNCH_A, hours=1)
    make_processor(embedder=OtherModel()).run_cycle()
    assert links() == []


def test_self_and_symmetric_duplicate_links_are_rejected_by_the_schema():
    src = fixture_source()
    a, b = add_article(src, "a one", None), add_article(src, "b two", None)
    with session()() as s:
        s.execute(text("INSERT INTO article_duplicate_links (id, article_id, related_article_id, match_type) "
                       "VALUES (gen_random_uuid(), :a, :b, 'exact_title')"), {"a": a, "b": b})
        s.commit()
        for x, y in ((b, a), (a, a)):
            with pytest.raises(IntegrityError):
                s.execute(text("INSERT INTO article_duplicate_links (id, article_id, related_article_id, match_type) "
                               "VALUES (gen_random_uuid(), :a, :b, 'exact_title')"), {"a": x, "b": y})
            s.rollback()


# --- entities and brand links -----------------------------------------------------------------
def test_brand_links_name_alias_multiple_brands_and_evidence():
    mama = add_brand("Mamaearth", ["Mama Earth"], domain="mamaearth.in")
    boat = add_brand("boAt", ["boAt Lifestyle"], domain="boat-lifestyle.com")
    add_brand("Zivame", domain="zivame.com")
    src = fixture_source()
    title = "Mama Earth and boAt Lifestyle sign Flipkart festive deal"
    summary = "Flipkart said the boat-themed campaign features Mamaearth and boAt products."
    a = add_article(src, title, summary)
    make_processor().run_cycle()
    rows = q("""SELECT ab.brand_id, ab.link_method, en.source_field, en.start_offset, en.end_offset, en.name,
                       en.extraction_method
                FROM article_brands ab JOIN article_entities en ON en.id = ab.evidence_entity_id
                WHERE ab.article_id = :a ORDER BY en.start_offset""", a=a)
    assert {(r[0], r[1]) for r in rows} == {(mama, "alias"), (boat, "alias")}  # first mention is evidence
    for _, _, field, start, end, name, _ in rows:  # traceable to the exact article text
        assert (title if field == "title" else summary)[start:end] == name
    # Zivame not mentioned; "boat-themed" did not link anything extra
    assert scalar("SELECT count(*) FROM article_brands WHERE article_id = :a", a=a) == 2


def test_unknown_organizations_preserved_unresolved_and_no_brand_created():
    add_brand("Mamaearth", domain="mamaearth.in")
    src = fixture_source()
    a = add_article(src, "Honasa Consumer shares rise after Nykaa listing", "Reserve Bank of India unchanged")
    make_processor().run_cycle()
    rows = q("""SELECT name, entity_type, resolution, extraction_method, brand_id FROM article_entities
                WHERE article_id = :a ORDER BY start_offset""", a=a)
    assert {r[0] for r in rows} == {"Honasa Consumer", "Nykaa", "Reserve Bank of India"}
    assert all(r[1:] == ("organization", "unresolved", "spacy_ner", None) for r in rows)
    assert scalar("SELECT count(*) FROM brands") == 1  # nothing auto-created
    assert scalar("SELECT count(*) FROM article_brands") == 0


def test_ambiguous_mention_is_recorded_not_linked():
    b1 = add_brand("Nova Foods", ["Nova"], domain="novafoods.example.com")
    b2 = add_brand("Nova Wear", ["Nova"], domain="novawear.example.com")
    src = fixture_source()
    a = add_article(src, "Nova opens flagship store in Pune", None)
    make_processor().run_cycle()
    [(resolution, candidates)] = q("SELECT resolution, candidate_brand_ids FROM article_entities WHERE article_id = :a",
                                   a=a)
    assert resolution == "ambiguous" and set(candidates) == {b1, b2}
    assert scalar("SELECT count(*) FROM article_brands") == 0


def test_generic_word_and_inactive_brands_are_not_linked():
    add_brand("boAt", domain="boat-lifestyle.com")
    add_brand("Zivame", domain="zivame.com", active=False)
    src = fixture_source()
    add_article(src, "Boat capsizes near Kochi; boats recovered", "A boat owner and Zivame shoppers")
    make_processor().run_cycle()
    assert scalar("SELECT count(*) FROM article_brands") == 0
    assert scalar("SELECT count(*) FROM article_entities WHERE extraction_method = 'known_brand_matcher'") == 0


# --- event candidates -------------------------------------------------------------------------
def events():
    return q("""SELECT e.id, e.brand_id, e.name, e.description, e.status, e.representative_article_id,
                       e.first_seen_at, e.last_seen_at FROM events e ORDER BY e.created_at""")


def members(event_id):
    return {r[0]: r for r in q("""SELECT article_id, is_representative, similarity_to_representative
                                  FROM event_articles WHERE event_id = :e""", e=event_id)}


def test_related_articles_grouped_unrelated_kept_separate():
    p = HashingEmbeddingProvider()
    assert cosine(p, " ".join(LAUNCH_A), " ".join(LAUNCH_B)) >= 0.6
    assert cosine(p, " ".join(LAUNCH_A), " ".join(EARNINGS)) < 0.6
    mama = add_brand("Mamaearth", domain="mamaearth.in")
    src1, src2 = fixture_source(), fixture_source()
    a = add_article(src1, *LAUNCH_A, hours=0)
    e = add_article(src1, *EARNINGS, hours=2)
    b = add_article(src2, *LAUNCH_B, hours=6)
    result = make_processor().run_cycle()
    assert result.total("events_created") == 1
    [(event_id, brand, name, description, status, rep, first, last)] = events()
    assert (brand, name, description, status, rep) == (mama, LAUNCH_A[0], LAUNCH_A[1], "candidate", a)
    assert (first, last) == (BASE_TIME, BASE_TIME + timedelta(hours=6))
    m = members(event_id)
    assert set(m) == {a, b} and m[a][1] is True and m[b][1] is False and m[b][2] >= 0.6
    assert e not in m  # same brand, same window, different announcement


def test_same_brand_within_window_alone_is_not_an_event():
    add_brand("Mamaearth", domain="mamaearth.in")
    src = fixture_source()
    add_article(src, *LAUNCH_A, hours=0)
    add_article(src, *EARNINGS, hours=1)
    make_processor().run_cycle()
    assert events() == []


def test_similar_articles_outside_event_window_not_grouped():
    add_brand("Mamaearth", domain="mamaearth.in")
    src = fixture_source()
    add_article(src, *LAUNCH_A, hours=0)
    add_article(src, *LAUNCH_B, hours=100)  # > 72 h
    make_processor().run_cycle()
    assert events() == []


def test_no_chaining_through_weakly_similar_articles():
    p = HashingEmbeddingProvider()
    core = "Mamaearth announces"
    a_text = core + " alpha bravo charlie delta echo foxtrot golf hotel"
    b_text = core + " alpha bravo charlie delta echo kilo lima mike"
    c_text = core + " alpha kilo lima mike november oscar papa quebec"
    assert cosine(p, a_text, b_text) >= 0.6 and cosine(p, b_text, c_text) >= 0.6
    assert cosine(p, a_text, c_text) < 0.6
    add_brand("Mamaearth", domain="mamaearth.in")
    src = fixture_source()
    a = add_article(src, a_text, None, hours=0)
    b = add_article(src, b_text, None, hours=1)
    c = add_article(src, c_text, None, hours=2)
    make_processor().run_cycle()
    [(event_id, *_)] = events()
    assert set(members(event_id)) == {a, b}  # C resembles B but not the representative A
    assert c not in members(event_id)


def test_third_related_article_joins_existing_event():
    add_brand("Mamaearth", domain="mamaearth.in")
    src = fixture_source()
    add_article(src, *LAUNCH_A, hours=0)
    add_article(src, *LAUNCH_B, hours=1)
    make_processor().run_cycle()
    c = add_article(src, LAUNCH_B[0] + " nationwide", LAUNCH_A[1], hours=30)
    result = make_processor().run_cycle()
    assert result.total("events_joined") == 1
    [(event_id, *_rest, last)] = events()
    assert c in members(event_id) and last == BASE_TIME + timedelta(hours=30)


def test_article_mentioning_two_brands_can_join_events_of_each():
    add_brand("Mamaearth", domain="mamaearth.in")
    add_brand("Zivame", domain="zivame.com")
    src = fixture_source()
    t = "Mamaearth and Zivame launch joint summer wellness collection online"
    add_article(src, t, "Mamaearth Zivame joint collection launch")
    add_article(src, t + " today", "Mamaearth Zivame joint collection launch details", hours=1)
    make_processor().run_cycle()
    assert len(events()) == 2  # one candidate per brand
    assert scalar("SELECT count(*) FROM event_articles") == 4


# --- idempotency ------------------------------------------------------------------------------
TABLES = ("article_embeddings", "article_duplicate_links", "article_entities", "article_brands", "events",
          "event_articles")


def snapshot():
    out = {}
    for t in TABLES:
        out[t] = scalar(f"SELECT count(*) FROM {t}")  # noqa: S608 (fixed table names)
    out["entity_ids"] = sorted(str(r[0]) for r in q("SELECT id FROM article_entities"))
    out["brand_links"] = sorted((str(r[0]), str(r[1]), str(r[2])) for r in
                                q("SELECT article_id, brand_id, evidence_entity_id FROM article_brands"))
    return out


def test_repeated_processing_creates_no_duplicate_records():
    add_brand("Mamaearth", ["Mama Earth"], domain="mamaearth.in")
    add_brand("boAt", domain="boat-lifestyle.com")
    src1, src2 = fixture_source(), fixture_source()
    add_article(src1, *LAUNCH_A, hours=0)
    add_article(src2, *LAUNCH_A, hours=1)
    add_article(src2, *LAUNCH_B, hours=2)
    add_article(src1, "boAt and Mama Earth unveil Honasa Consumer collab", "Flipkart exclusive", hours=3)
    make_processor().run_cycle()
    first = snapshot()
    assert all(first[t] > 0 for t in TABLES)
    assert make_processor().run_cycle().total("claimed") == 0  # nothing pending: no-op
    with session()() as s:  # force a full re-run of every article
        s.execute(text("UPDATE articles SET processing_status = 'pending'"))
        s.commit()
    result = make_processor().run_cycle()
    assert result.total("completed") == 4
    assert snapshot() == first


def test_requeue_stale_versions():
    src = fixture_source()
    add_article(src, *LAUNCH_A)
    make_processor().run_cycle()
    with session()() as s:
        s.execute(text("UPDATE articles SET processing_version = 'p0-old'"))
        s.commit()
    p = make_processor()
    assert p.requeue(stale_versions=True) == 1
    assert p.run_cycle().total("completed") == 1
    assert scalar("SELECT processing_version FROM articles") == p.version


def test_bounded_stale_requeue_takes_recent_unlinked_articles_newest_first():
    src = fixture_source()
    old = add_article(src, "Old unrelated story", "Nothing here.", hours=0)
    new1 = add_article(src, "Recent story one", "Nothing here either.", hours=10)
    new2 = add_article(src, "Recent story two", "Still nothing.", hours=20)
    make_processor().run_cycle()
    with session()() as s:
        s.execute(text("UPDATE articles SET processing_version = 'p0-old'"))
        s.execute(text("UPDATE articles SET published_at = now() - interval '60 days' WHERE id = :a"), {"a": old})
        s.execute(text("UPDATE articles SET published_at = now() - interval '1 day' WHERE id = :a"), {"a": new1})
        s.execute(text("UPDATE articles SET published_at = now() - interval '2 hours' WHERE id = :a"), {"a": new2})
        s.commit()
    p = make_processor()
    assert p.requeue(stale_versions=True, since_days=14, limit=1, unlinked_only=True) == 1
    assert scalar(f"SELECT processing_status FROM articles WHERE id = '{new2}'") == "pending"
    assert p.requeue(stale_versions=True, since_days=14, unlinked_only=True) == 1  # new1 (new2 is queued), never old
    assert scalar(f"SELECT processing_status FROM articles WHERE id = '{old}'") == "completed"


# --- failures, retries, recovery, concurrency, shutdown ----------------------------------------
def test_model_failure_marks_batch_failed_then_retry_succeeds():
    src = fixture_source()
    a = add_article(src, *LAUNCH_A)
    result = make_processor(embedder=FailingEmbeddingProvider()).run_cycle()
    assert result.total("failed") == 1
    status, attempts, error = q("SELECT processing_status, processing_attempts, processing_error FROM articles")[0]
    assert (status, attempts) == ("failed", 1)
    assert error == "embedding: RuntimeError: simulated model failure"
    assert scalar("SELECT count(*) FROM article_embeddings") == 0
    make_processor().run_cycle()
    assert q("SELECT processing_status, processing_attempts, processing_error FROM articles WHERE id = :a", a=a) == \
        [("completed", 2, None)]


def test_max_attempts_then_manual_retry():
    src = fixture_source()
    add_article(src, *LAUNCH_A)
    failing = make_processor(embedder=FailingEmbeddingProvider(), processing_max_attempts=2)
    failing.run_cycle()
    failing.run_cycle()
    assert q("SELECT processing_status, processing_attempts FROM articles") == [("failed", 2)]
    assert failing.run_cycle().total("claimed") == 0  # attempts exhausted: not retried automatically
    good = make_processor(processing_max_attempts=2)
    assert good.requeue(failed=True) == 1
    assert good.run_cycle().total("completed") == 1


def test_retry_respects_backoff():
    src = fixture_source()
    add_article(src, *LAUNCH_A)
    make_processor(embedder=FailingEmbeddingProvider(), processing_retry_backoff_seconds=3600).run_cycle()
    assert make_processor(processing_retry_backoff_seconds=3600).run_cycle().total("claimed") == 0


def test_persist_failure_rolls_back_only_that_article(monkeypatch):
    add_brand("Mamaearth", domain="mamaearth.in")
    src = fixture_source()
    bad = add_article(src, *LAUNCH_A, hours=0)
    good = add_article(src, *EARNINGS, hours=1)
    real = service_module.find_duplicates

    def flaky(session, **kw):
        if kw["article_id"] == bad:
            raise RuntimeError("simulated database error at https://db.example.com/x?token=secret")
        return real(session, **kw)

    monkeypatch.setattr(service_module, "find_duplicates", flaky)
    result = make_processor().run_cycle()
    assert (result.total("completed"), result.total("failed")) == (1, 1)
    status, error = q("SELECT processing_status, processing_error FROM articles WHERE id = :a", a=bad)[0]
    assert status == "failed" and "token=secret" not in error and "https://db.example.com/x" in error
    for t in ("article_embeddings", "article_entities", "article_brands"):  # nothing partial for `bad`
        assert scalar(f"SELECT count(*) FROM {t} WHERE article_id = :a", a=bad) == 0  # noqa: S608
    assert scalar("SELECT count(*) FROM article_embeddings WHERE article_id = :a", a=good) == 1


def test_recovery_after_worker_interruption_and_stale_claim_cannot_write():
    src = fixture_source()
    a = add_article(src, *LAUNCH_A)
    crashed = make_processor()
    [claimed] = crashed.claim_batch(10)  # worker dies here: article stuck in 'processing'
    assert make_processor().run_cycle().total("claimed") == 0  # not stale yet (30 min default)
    rescuer = make_processor(processing_stale_after_seconds=0)
    result = rescuer.run_cycle()
    assert result.recovered == 1 and result.total("completed") == 1
    assert q("SELECT processing_status, processing_attempts FROM articles WHERE id = :a", a=a) == [("completed", 2)]
    # The original worker resumes late: its claim stamp no longer matches, so it cannot write.
    emb = crashed.embedder
    inp = build_input(emb, claimed.title, claimed.summary)
    with pytest.raises(ClaimLost):
        crashed._persist(claimed, inp, emb.embed([inp.text])[0], [], service_module.BatchResult())


def test_concurrent_workers_claim_disjoint_batches():
    src = fixture_source()
    ids = {add_article(src, f"Synthetic article number {i} about markets", None, hours=i) for i in range(20)}
    p1, p2 = make_processor(), make_processor()
    claims: dict[str, list] = {}
    barrier = threading.Barrier(2)

    def claim(name, p):
        barrier.wait()
        claims[name] = [a.id for a in p.claim_batch(15)]

    threads = [threading.Thread(target=claim, args=(n, p)) for n, p in (("one", p1), ("two", p2))]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not set(claims["one"]) & set(claims["two"])
    assert set(claims["one"]) | set(claims["two"]) == ids


def test_concurrent_workers_produce_one_link_and_one_event():
    add_brand("Mamaearth", domain="mamaearth.in")
    src1, src2 = fixture_source(), fixture_source()
    for i in range(6):  # three exact-duplicate pairs + one related article per pair
        add_article(src1, *LAUNCH_A, hours=i * 100)
        add_article(src2, *LAUNCH_A, hours=i * 100 + 1)
    workers = [make_processor(processing_batch_size=2) for _ in range(3)]
    threads = [threading.Thread(target=w.run_cycle) for w in workers]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert scalar("SELECT count(*) FROM articles WHERE processing_status = 'completed'") == 12
    assert scalar("SELECT count(*) FROM article_duplicate_links") == 6
    assert scalar("SELECT count(*) FROM events") == 6
    assert scalar("SELECT count(*) FROM event_articles") == 12


def test_graceful_stop_releases_claimed_articles():
    src = fixture_source()
    for i in range(3):
        add_article(src, f"Synthetic article {i} for shutdown", None, hours=i)
    p = make_processor()
    p.stop.set()
    articles = p.claim_batch(10)
    assert p.release(articles) == 3
    assert q("SELECT DISTINCT processing_status, processing_attempts FROM articles") == [("pending", 0)]
    assert p.run_cycle().batches == []  # stop requested: no new batch


def test_wrong_embedding_dimensions_rejected_at_startup():
    class Big(HashingEmbeddingProvider):
        dimensions = 768

    with pytest.raises(ValueError, match="768 dimensions"):
        make_processor(embedder=Big())
