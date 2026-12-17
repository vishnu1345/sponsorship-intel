"""SYNTHETIC search fixtures (invented brands, example.com URLs; _test database only) and an in-process
query embedder over the deterministic hashing test embedder (tests never load a real model)."""

from __future__ import annotations

import uuid

from sqlalchemy import text

from app.db import get_sessionmaker
from app.embeddings import jobs
from app.embeddings.client import QueryEmbedding, QueryEmbeddingUnavailable
from app.embeddings.versions import get_active
from app.models import Brand, BrandAlias, BrandNiche, BrandTaxonomyTerm, Niche
from app.normalization import normalize_name
from app.search.service import SearchService
from app.seed import run_seed
from tests.crawler_helpers import add_source
from tests.processing_helpers import HashingEmbeddingProvider, add_article, make_extractor, make_processor


class LocalQueryEmbedder:
    def __init__(self, provider=None, *, fail: bool = False) -> None:
        self.provider = provider or HashingEmbeddingProvider()
        self.fail = fail
        self.calls: list[str] = []

    def embed_query(self, query: str) -> QueryEmbedding:
        self.calls.append(query)
        if self.fail:
            raise QueryEmbeddingUnavailable("simulated outage")
        return QueryEmbedding(self.provider.embed([query])[0], self.provider.model_name, self.provider.model_revision)


def service(embedder=None, **kw) -> SearchService:
    return SearchService(get_sessionmaker(), embedder if embedder is not None else LocalQueryEmbedder(), **kw)


def add_registry_brand(name: str, *, description: str | None, industries: list[str], business_models: list[str] = (),
                       aliases: list[str] = (), niches: list[str] = (), active: bool = True) -> uuid.UUID:
    with get_sessionmaker()() as s:
        terms = s.query(BrandTaxonomyTerm).filter(BrandTaxonomyTerm.key.in_([*industries, *business_models])).all()
        domain = normalize_name(name).replace(" ", "") + ".example.com"
        brand = Brand(name=name, normalized_name=normalize_name(name), description=description,
                      website=f"https://{domain}/", canonical_domain=domain, is_active=active, terms=terms)
        s.add(brand)
        s.flush()
        for alias in aliases:
            s.add(BrandAlias(brand_id=brand.id, alias=alias, normalized_alias=normalize_name(alias)))
        for slug in niches:
            niche_id = s.query(Niche.id).filter(Niche.slug == slug).scalar()
            s.add(BrandNiche(brand_id=brand.id, niche_id=niche_id, assignment_method="manual"))
        s.commit()
        return brand.id


ARTICLES = {
    "serum": ("Verdana Botanics launches organic face serum range",
              "The plant-based organic skincare label adds a vitamin C face serum and a natural moisturiser."),
    "headset": ("Pixelcore unveils wireless gaming headset for mobile gamers",
                "The gaming accessories maker adds a low-latency wireless headset aimed at mobile gaming esports players."),
    "collab": ("Threadloop and Pixelcore team up on recycled gaming merch",
               "The sustainable fashion label and the gaming accessories maker release hoodies made from recycled fabric."),
    "diwali": ("Diwali sale brings festive discounts on skincare and headphones",
               "Retailers announce Diwali promotions with festive offers on wireless headphones and skincare gift sets."),
    "market": ("Stock market closes higher as investors buy bank shares",
               "Benchmark indices rose as investors bought banking and IT shares ahead of quarterly results."),
}


def search_corpus() -> dict:
    """Seed niches + 4 synthetic brands + 5 articles (one source) + 1 article on an inactive source, processed
    (brand links via the matcher) and embedded in the active test version."""
    with get_sessionmaker()() as s:
        run_seed(s)
    ids: dict = {"brands": {}, "articles": {}}
    ids["brands"]["verdana"] = add_registry_brand(
        "Verdana Botanics", description="Plant-based organic skincare brand selling face serums and moisturisers.",
        industries=["beauty_personal_care"], business_models=["d2c"], aliases=["Verdana"], niches=["organic-skincare"])
    ids["brands"]["pixelcore"] = add_registry_brand(
        "Pixelcore", description="Gaming accessories maker: wireless headsets and controllers for mobile and PC gamers.",
        industries=["consumer_electronics"], niches=["gaming-accessories"])
    ids["brands"]["threadloop"] = add_registry_brand(
        "Threadloop", description="Sustainable fashion label making clothes from recycled fabrics.",
        industries=["fashion_apparel"], business_models=["d2c", "b2c"], niches=["sustainable-fashion"])
    ids["brands"]["fundwise"] = add_registry_brand("Fundwise", description=None, industries=["finance_fintech"])
    source = add_source("SYNTHETIC search fixture source", f"https://fixtures.example.com/{uuid.uuid4().hex}.xml")
    inactive = add_source("SYNTHETIC inactive source", f"https://fixtures.example.com/{uuid.uuid4().hex}.xml",
                          active=False)
    ids["source"], ids["inactive_source"] = source, inactive
    for hours, (key, (title, summary)) in enumerate(ARTICLES.items()):
        ids["articles"][key] = add_article(source, title, summary, hours=24 * hours, slug=f"search-{key}")
    ids["articles"]["inactive"] = add_article(inactive, "Verdana Botanics organic serum review",
                                              "An organic skincare serum review.", hours=1, slug="search-inactive")
    make_processor(extractor=make_extractor({})).run_cycle()
    embed_registry()
    return ids


def embed_registry(provider=None) -> None:
    sessions = get_sessionmaker()
    with sessions() as s:
        version = get_active(s)
    for kind in ("brands", "niches"):
        jobs.backfill_entities(sessions, provider or HashingEmbeddingProvider(), version, kind)


def linked_brand_names(article_id) -> list[str]:
    with get_sessionmaker()() as s:
        return list(s.scalars(text("SELECT b.name FROM article_brands ab JOIN brands b ON b.id = ab.brand_id "
                                   "WHERE ab.article_id = :a ORDER BY b.name"), {"a": article_id}))
