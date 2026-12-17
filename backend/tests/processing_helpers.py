"""Deterministic fixtures for article-processing tests. No model downloads, no network.

* HashingEmbeddingProvider: bag-of-words hashed into 384 dims (L2-normalized). Similar word sets
  -> high cosine similarity; a TEST DOUBLE only, never used by the worker.
* make_extractor(): blank spaCy English pipeline + an EntityRuler that plays the role of the
  pretrained NER for the given ORG/PRODUCT phrases (spaCy's tokenizer and PhraseMatcher are real).
* All brand/article fixtures below are SYNTHETIC test data (example.com URLs).
"""

from __future__ import annotations

import hashlib
import math
import os
import re
import uuid
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta

import spacy
from sqlalchemy.orm import sessionmaker

from app.crawler.normalize import content_hash
from app.db import get_sessionmaker
from app.models import Article, Brand, BrandAlias
from app.normalization import normalize_name
from app.processing.config import ProcessingSettings
from app.processing.entities import EntityExtractor
from app.processing.service import ArticleProcessor
from tests.crawler_helpers import add_source

_WORD = re.compile(r"\S+")
BASE_TIME = datetime(2026, 12, 10, 9, 0, tzinfo=UTC)


class HashingEmbeddingProvider:
    model_name = "test/hashing-bow"
    model_revision = "test-rev-1"
    dimensions = 384

    def __init__(self, max_input_tokens: int = 64) -> None:
        self.max_input_tokens = max_input_tokens
        self.calls: list[list[str]] = []

    def count_tokens(self, text: str) -> int:
        return len(_WORD.findall(text))

    def truncate_to_tokens(self, text: str, max_tokens: int) -> str:
        if max_tokens <= 0:
            return ""
        words = list(_WORD.finditer(text))
        return text if len(words) <= max_tokens else text[: words[max_tokens - 1].end()]

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        self.calls.append(list(texts))
        out = []
        for text in texts:
            vec = [0.0] * self.dimensions
            for word in re.findall(r"[a-z0-9]+", text.lower()):
                vec[int(hashlib.sha256(word.encode()).hexdigest(), 16) % self.dimensions] += 1.0
            norm = math.sqrt(sum(x * x for x in vec)) or 1.0
            out.append([x / norm for x in vec])
        return out


class FailingEmbeddingProvider(HashingEmbeddingProvider):
    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        raise RuntimeError("simulated model failure")


DEFAULT_NER = {
    "ORG": ["Honasa Consumer", "Flipkart", "Reserve Bank of India", "Nykaa", "Mamaearth", "boAt Lifestyle"],
    "PRODUCT": ["Airdopes 500"],
}


def make_extractor(ner: dict[str, list[str]] | None = None) -> EntityExtractor:
    nlp = spacy.blank("en")
    patterns = [{"label": label, "pattern": phrase}
                for label, phrases in (DEFAULT_NER if ner is None else ner).items() for phrase in phrases]
    if patterns:  # an EntityRuler without patterns warns on every call
        nlp.add_pipe("entity_ruler").add_patterns(patterns)
    return EntityExtractor(nlp)


def settings(**overrides) -> ProcessingSettings:
    values = {"database_url": os.environ["DATABASE_URL"], "processing_batch_size": 10,
              "processing_retry_backoff_seconds": 0, "processing_stale_after_seconds": 1800,
              "event_similarity_threshold": 0.6, "duplicate_similarity_threshold": 0.95} | overrides
    return ProcessingSettings(**values)


def make_processor(embedder=None, extractor=None, **overrides) -> ArticleProcessor:
    return ArticleProcessor(get_sessionmaker(), settings(**overrides), embedder or HashingEmbeddingProvider(),
                            extractor or make_extractor())


def add_brand(name: str, aliases: Sequence[str] = (), *, domain: str | None = None, active: bool = True) -> uuid.UUID:
    with get_sessionmaker()() as s:
        brand = Brand(name=name, normalized_name=normalize_name(name), canonical_domain=domain,
                      website=f"https://{domain}/" if domain else None, is_active=active)
        s.add(brand)
        s.flush()
        for alias in aliases:
            s.add(BrandAlias(brand_id=brand.id, alias=alias, normalized_alias=normalize_name(alias)))
        s.commit()
        return brand.id


def fixture_source() -> uuid.UUID:
    return add_source("SYNTHETIC test fixture source", f"https://fixtures.example.com/{uuid.uuid4().hex}.xml")


def add_article(source_id: uuid.UUID, title: str, summary: str | None = None, *, hours: float = 0,
                published: bool = True, slug: str | None = None) -> uuid.UUID:
    when = BASE_TIME + timedelta(hours=hours)
    url = f"https://fixtures.example.com/a/{slug or uuid.uuid4().hex}"
    with get_sessionmaker()() as s:
        article = Article(source_id=source_id, title=title, summary=summary, url=url, normalized_url=url,
                          published_at=when if published else None, content_hash=content_hash(title, summary),
                          fetched_at=when + timedelta(minutes=5))
        s.add(article)
        s.commit()
        return article.id


def session() -> sessionmaker:
    return get_sessionmaker()
