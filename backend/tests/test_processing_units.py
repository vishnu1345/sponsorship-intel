"""Pure unit tests: embedding input construction, vector validation, brand case policy,
known-brand matching and entity offsets. No models are downloaded (see processing_helpers)."""

import math
import uuid

import pytest

from app.processing.embeddings import build_input, input_hash, validate_vector, vector_literal
from app.processing.entities import BrandLexicon, SurfaceForm, case_policy
from app.normalization import normalize_name
from tests.processing_helpers import HashingEmbeddingProvider, make_extractor

BOAT, MAMA, ZIV, NOVA1, NOVA2 = (uuid.uuid4() for _ in range(5))


def lexicon() -> BrandLexicon:
    def form(brand, text, kind):
        return SurfaceForm(brand, text, normalize_name(text), kind, case_policy(text))
    return BrandLexicon([
        form(BOAT, "boAt", "name"), form(BOAT, "boAt Lifestyle", "alias"),
        form(MAMA, "Mamaearth", "name"), form(MAMA, "Mama Earth", "alias"),
        form(ZIV, "Zivame", "name"),
        form(NOVA1, "Nova Foods", "name"), form(NOVA1, "Nova", "alias"),
        form(NOVA2, "Nova Wear", "name"), form(NOVA2, "Nova", "alias"),
    ])


# --- embedding input ------------------------------------------------------------------------
def test_input_title_only_when_summary_missing_or_empty():
    p = HashingEmbeddingProvider()
    for summary in (None, "", "   "):
        built = build_input(p, "Mamaearth launches sunscreen", summary)
        assert built.text == "Mamaearth launches sunscreen" and not built.truncated
    assert built.input_hash == input_hash(p.model_name, p.model_revision, built.text)


def test_long_summary_is_truncated_at_token_boundary_and_title_kept():
    p = HashingEmbeddingProvider(max_input_tokens=12)
    title = "Mamaearth launches sunscreen"  # 3 tokens
    summary = " ".join(f"word{i}" for i in range(100))
    built = build_input(p, title, summary)
    assert built.truncated
    assert built.text.startswith(title + "\n")
    assert p.count_tokens(built.text) <= p.max_input_tokens - 2
    assert built.text.split("\n", 1)[1] == " ".join(f"word{i}" for i in range(7))  # 12 - 2 margin - 3
    assert build_input(p, title, summary) == built  # deterministic


def test_pathological_title_longer_than_budget_is_truncated_and_summary_dropped():
    p = HashingEmbeddingProvider(max_input_tokens=6)
    built = build_input(p, "one two three four five six seven", "summary text")
    assert built.text == "one two three four" and built.truncated


def test_input_hash_depends_on_model_and_revision():
    assert input_hash("m", "r1", "x") != input_hash("m", "r2", "x") != input_hash("n", "r1", "x")


def test_validate_vector_dimensions_and_normalization():
    v = validate_vector([3.0, 4.0] + [0.0] * 382, 384)
    assert len(v) == 384 and math.isclose(sum(x * x for x in v), 1.0)
    with pytest.raises(ValueError, match="383 dimensions"):
        validate_vector([1.0] * 383, 384)
    with pytest.raises(ValueError, match="non-finite"):
        validate_vector([float("nan")] + [1.0] * 383, 384)
    with pytest.raises(ValueError, match="zero"):
        validate_vector([0.0] * 384, 384)
    assert vector_literal([0.5, -1.0]) == "[0.5,-1]"


def test_hashing_provider_dimensions():
    vectors = HashingEmbeddingProvider().embed(["a b c", "d"])
    assert [len(v) for v in vectors] == [384, 384]


# --- case policy and resolution ---------------------------------------------------------------
@pytest.mark.parametrize(("form", "policy"), [
    ("boAt", "exact_case"), ("iPhone", "exact_case"), ("boAt Lifestyle", "exact_case"),
    ("Mamaearth", "case_or_upper"), ("Zivame", "case_or_upper"), ("Mama Earth", "case_insensitive"),
])
def test_case_policy(form, policy):
    assert case_policy(form) == policy


@pytest.mark.parametrize(("mention", "expected"), [
    ("boAt", "linked"), ("boat", "unresolved"), ("Boat", "unresolved"), ("BOAT", "unresolved"),
    ("boAt Lifestyle", "linked"), ("boat lifestyle", "unresolved"),
    ("Mamaearth", "linked"), ("MAMAEARTH", "linked"), ("mama earth", "linked"), ("MAMA EARTH", "linked"),
    ("Zivame", "linked"), ("Nova", "ambiguous"), ("Nova Foods", "linked"), ("Honasa", "unresolved"),
])
def test_resolution(mention, expected):
    assert lexicon().resolve(mention).resolution == expected


def test_resolution_methods_and_ambiguity_candidates():
    lex = lexicon()
    assert lex.resolve("Mamaearth").link_method == "exact_name"
    assert lex.resolve("Mama Earth").link_method == "alias"
    assert lex.resolve("Mamaearth").brand_id == MAMA
    amb = lex.resolve("Nova")
    assert amb.brand_id is None and set(amb.candidate_brand_ids) == {NOVA1, NOVA2}


# --- extraction -----------------------------------------------------------------------------
def _matched(title, summary=None):
    return [e for e in make_extractor({"ORG": []}).extract(title, summary, lexicon())
            if e.extraction_method == "known_brand_matcher"]


def test_matcher_is_token_bounded_no_substrings():
    assert _matched("Boats and boating: Zivameish trend, MamaearthX and unboAted") == []


def test_matcher_generic_word_boat_is_not_the_brand():
    assert _matched("A boat capsized; BOAT owners and Boat clubs react") == []
    hits = _matched("boAt's new earbuds; a boat in the harbour")
    assert [(e.name, e.resolution.brand_id) for e in hits] == [("boAt", BOAT)]


def test_matcher_prefers_longest_span_and_alias():
    hits = _matched("boAt Lifestyle files for IPO")
    assert [(e.name, e.resolution.link_method) for e in hits] == [("boAt Lifestyle", "alias")]


def test_offsets_point_into_the_source_field():
    title = "Zivame and Mamaearth team up"
    summary = "The MAMA EARTH range, said Zivame, ships in May."
    entities = make_extractor({"ORG": ["Honasa Consumer"]}).extract(title, summary, lexicon())
    assert entities
    for e in entities:
        field = title if e.source_field == "title" else summary
        assert field[e.start_offset:e.end_offset] == e.name
    assert {(e.source_field, e.name) for e in entities} == {
        ("title", "Zivame"), ("title", "Mamaearth"), ("summary", "MAMA EARTH"), ("summary", "Zivame")}


def test_ner_keeps_orgs_and_products_unknown_orgs_unresolved():
    extractor = make_extractor({"ORG": ["Honasa Consumer", "Mamaearth"], "PRODUCT": ["Airdopes 500"],
                                "GPE": ["Delhi"]})
    entities = extractor.extract("Honasa Consumer, parent of Mamaearth, eyes Delhi", "Airdopes 500 sold out",
                                 lexicon())
    ner = {(e.name, e.entity_type, e.resolution.resolution) for e in entities if e.extraction_method == "spacy_ner"}
    assert ner == {("Honasa Consumer", "organization", "unresolved"), ("Mamaearth", "organization", "linked"),
                   ("Airdopes 500", "product", "unresolved")}  # GPE dropped


def test_empty_summary_and_no_matches():
    assert make_extractor({"ORG": []}).extract("Markets close flat", None, lexicon()) == []
    assert make_extractor({"ORG": []}).extract("Markets close flat", "", lexicon()) == []
