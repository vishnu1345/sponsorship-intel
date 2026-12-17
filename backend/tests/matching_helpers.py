"""SYNTHETIC matching fixtures (invented brands, events and creators; example.com URLs; _test database only).
Nothing here is a real sponsorship opportunity. Embeddings come from the deterministic hashing test embedder."""

from __future__ import annotations

import hashlib
import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import text

from app.crawler.normalize import content_hash
from app.db import get_sessionmaker
from app.embeddings.client import LocalDocumentEmbedder
from app.legal import CURRENT_TERMS_VERSION
from app.matching.service import MatchingService
from app.models import AgentRun, Article, CreatorNiche, CreatorProfile, DiscoveryCandidate, DiscoveryEvidence, Event, \
    EventArticle, Niche, User
from app.seed import run_seed
from tests.crawler_helpers import add_source
from tests.processing_helpers import HashingEmbeddingProvider
from tests.search_helpers import add_registry_brand, embed_registry

NOW = datetime(2026, 12, 18, 12, 0, tzinfo=UTC)


def days_ago(d: float) -> datetime:
    return NOW - timedelta(days=d)


def seed_niches() -> None:
    with get_sessionmaker()() as s:
        run_seed(s)


def niche_id(slug: str) -> uuid.UUID:
    with get_sessionmaker()() as s:
        return s.query(Niche.id).filter(Niche.slug == slug).scalar()


def add_creator(email: str, categories: list[str], *, audience: int = 10_000, keywords: list[str] = (),
                description: str | None = None, niches: list[str] = (), onboarded: bool = True,
                active: bool = True) -> uuid.UUID:
    with get_sessionmaker()() as s:
        user = User(email=email, hashed_password="x", is_active=active, terms_accepted_at=NOW,
                    terms_version=CURRENT_TERMS_VERSION)
        s.add(user)
        s.flush()
        p = CreatorProfile(user_id=user.id, display_name=email.split("@")[0], categories=categories,
                           audience_size=audience, ig_handle=email.split("@")[0].replace("-", "_")[:30],
                           onboarding_completed_at=NOW if onboarded else None, keywords=list(keywords),
                           content_description=description)
        s.add(p)
        s.flush()
        for slug in niches:
            s.add(CreatorNiche(creator_profile_id=p.id, niche_id=s.query(Niche.id).filter(Niche.slug == slug).scalar()))
        s.commit()
        return p.id


_source: dict = {}


def source(name: str = "SYNTHETIC matching news", source_type: str = "rss") -> uuid.UUID:
    key = (name, source_type)
    if key not in _source or not _exists("sources", _source[key]):
        _source[key] = add_source(name, f"https://fixtures.example.com/{uuid.uuid4().hex}.xml", source_type=source_type)
    return _source[key]


def _exists(table: str, ident) -> bool:
    with get_sessionmaker()() as s:
        return bool(s.execute(text(f"SELECT 1 FROM {table} WHERE id = :i"), {"i": ident}).first())


def article(title: str, summary: str | None, published: datetime | None, *, src: uuid.UUID | None = None,
            url: str | None = None, same_content_as: str | None = None) -> uuid.UUID:
    url = url or f"https://fixtures.example.com/m/{uuid.uuid4().hex}"
    with get_sessionmaker()() as s:
        a = Article(source_id=src or source(), title=title, summary=summary, url=url, normalized_url=url,
                    published_at=published, content_hash=content_hash(*(same_content_as or (title, summary))) if
                    isinstance(same_content_as, tuple) else content_hash(title, summary),
                    fetched_at=(published or NOW) + timedelta(minutes=5))
        s.add(a)
        s.commit()
        return a.id


def add_event(brand_id: uuid.UUID, title: str, *, signal: str | None, articles: list[uuid.UUID],
              status: str = "accepted", description: str | None = None, event_date: datetime | None = None,
              expires_at: datetime | None = None, confirmed: bool = False, unresolved: bool = False,
              min_audience: int | None = None, first_seen: datetime | None = None) -> uuid.UUID:
    with get_sessionmaker()() as s:
        published = [s.get(Article, a).published_at for a in articles]
        dated = sorted(p for p in published if p)
        first = first_seen or (dated[0] if dated else NOW - timedelta(days=1))
        ev = Event(brand_id=brand_id, name=title, description=description, status=status, origin="article_grouping",
                   signal_type=signal, representative_article_id=articles[0], embedding_model="test/hashing-bow",
                   embedding_model_revision="test-rev-1", first_seen_at=first, last_seen_at=max([first, *dated]),
                   event_date=event_date, event_date_source="reviewer" if event_date else None, expires_at=expires_at,
                   creator_collaboration_confirmed=confirmed, has_unresolved_information=unresolved,
                   min_audience_size=min_audience, reviewed_at=NOW - timedelta(hours=1) if status != "candidate" else None)
        s.add(ev)
        s.flush()
        for i, a in enumerate(articles):
            s.add(EventArticle(event_id=ev.id, article_id=a, brand_id=brand_id, is_representative=i == 0,
                               similarity_to_representative=None if i == 0 else 0.9))
        s.commit()
        return ev.id


def add_candidate(brand_id: uuid.UUID | None, title: str, fact: str, *, signal: str, status: str = "pending_review",
                  evidence: list[dict], event_id: uuid.UUID | None = None, confirmed: bool = False,
                  categories: list[str] = ("beauty",)) -> uuid.UUID:
    with get_sessionmaker()() as s:
        run = AgentRun(agent_type="outbound_discovery", objective="synthetic", status="completed", provider="mock",
                       model="mock", search_provider="disabled", budgets={}, started_at=NOW, finished_at=NOW)
        s.add(run)
        s.flush()
        c = DiscoveryCandidate(agent_run_id=run.id, brand_id=brand_id,
                               brand_resolution="existing" if brand_id else "proposed",
                               proposed_brand_name=None if brand_id else "Unknown Co",
                               proposed_brand_normalized_name=None if brand_id else "unknown co",
                               title=title, observed_fact=fact, signal_type=signal, opportunity_hypothesis="synthetic test hypothesis",
                               relevant_creator_categories=list(categories), status=status,
                               finding_kind="existing_event_evidence" if event_id else "new_event", event_id=event_id,
                               dedup_key=hashlib.sha256(uuid.uuid4().bytes).hexdigest(),
                               sponsorship_confirmed=confirmed and status == "accepted",
                               reviewed_at=NOW if status != "pending_review" else None)
        s.add(c)
        s.flush()
        for e in evidence:
            s.add(DiscoveryEvidence(candidate_id=c.id, evidence_type=e.get("type", "webpage"), url=e["url"],
                                    normalized_url=e["url"], source_title=e.get("title"), published_at=e.get("published"),
                                    retrieved_at=NOW, excerpt=e.get("excerpt"), supports_claim=e.get("claim", fact),
                                    article_id=e.get("article_id"), source_id=e.get("source_id")))
        s.commit()
        return c.id


def embedder() -> LocalDocumentEmbedder:
    return LocalDocumentEmbedder(HashingEmbeddingProvider(max_input_tokens=256))


def matcher(**kw) -> MatchingService:
    return MatchingService(get_sessionmaker(), kw.pop("embedder", embedder()), **kw)


def leads_of(creator_id: uuid.UUID) -> list[dict]:
    with get_sessionmaker()() as s:
        return [dict(r._mapping) for r in s.execute(text(
            "SELECT l.*, e.name AS event_name FROM leads l JOIN events e ON e.id = l.event_id "
            "WHERE creator_id = :c ORDER BY score DESC, l.id"), {"c": creator_id})]


def beauty_world() -> dict:
    """Seed niches + synthetic brands across industries + accepted events of varied signals + a beauty creator."""
    seed_niches()
    b = {
        "glowleaf": add_registry_brand("Glowleaf Organics", description="Organic skincare brand: face serums, sunscreen.",
                                       industries=["beauty_personal_care"], niches=["organic-skincare"]),
        "lumina": add_registry_brand("Lumina Haircare", description="Haircare brand: shampoos and hair oils.",
                                     industries=["beauty_personal_care"], niches=["haircare"]),
        "voltix": add_registry_brand("Voltix Audio", description="Wireless earbuds and speakers.",
                                     industries=["consumer_electronics"], niches=["audio-wearables"]),
        "ledgerly": add_registry_brand("Ledgerly", description="Personal finance app for loans and investing.",
                                       industries=["finance_fintech"]),
        "threadly": add_registry_brand("Threadly", description="Fashion label: kurtas and streetwear.",
                                       industries=["fashion_apparel"]),
    }
    embed_registry(HashingEmbeddingProvider(max_input_tokens=256))
    a = lambda t, s, d, **kw: article(t, s, days_ago(d), **kw)  # noqa: E731
    e = {
        "glow_recruit": add_event(b["glowleaf"], "Glowleaf Organics invites skincare creators for serum campaign",
                                  signal="public_creator_recruitment", confirmed=True, expires_at=NOW + timedelta(days=10),
                                  articles=[a("Glowleaf Organics invites skincare creators for serum campaign",
                                              "The organic skincare brand calls for beauty influencers to apply.", 2)]),
        "glow_launch": add_event(b["glowleaf"], "Glowleaf Organics launches vitamin C sunscreen",
                                 signal="product_launch",
                                 articles=[a("Glowleaf Organics launches vitamin C sunscreen",
                                             "New organic skincare sunscreen range.", 5)]),
        "lumina_season": add_event(b["lumina"], "Lumina Haircare festive haircare offers",
                                   signal="seasonal_promotion",
                                   articles=[a("Lumina Haircare festive haircare offers", "Discounts on hair oils.", 3)]),
        "voltix_influencer": add_event(b["voltix"], "Voltix Audio influencer campaign for new earbuds",
                                       signal="influencer_campaign", confirmed=True,
                                       articles=[a("Voltix Audio influencer campaign for new earbuds",
                                                   "Tech creators to review wireless earbuds.", 2)]),
        "ledgerly_recruit": add_event(b["ledgerly"], "Ledgerly recruits creators for loan app promotion",
                                      signal="public_creator_recruitment", confirmed=True,
                                      articles=[a("Ledgerly recruits creators for loan app promotion",
                                                  "Finance app seeks finance creators.", 1)]),
        "threadly_funding": add_event(b["threadly"], "Threadly raises seed funding",
                                      signal="funding_announcement",
                                      articles=[a("Threadly raises seed funding", "Fashion label raises money.", 4)]),
    }
    c = add_creator("beauty-creator@example.com", ["beauty"], keywords=["sunscreen", "serum"],
                    niches=["skincare"], description="Skincare routines and organic beauty product reviews.")
    return {"brands": b, "events": e, "creator": c}
