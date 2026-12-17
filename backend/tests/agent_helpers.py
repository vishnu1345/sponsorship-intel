"""Deterministic fixtures for discovery-agent tests: scripted LLM, mocked HTTP and DNS, mock
search. No model, no network. All brands, articles, pages and creators are SYNTHETIC
(invented names, example.com / example.org URLs) and live only in the _test database."""

from __future__ import annotations

import os
import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

import httpx

from app.agents.config import AgentSettings
from app.agents.ledger import RunLedger
from app.agents.llm.mock import MockProvider, call
from app.agents.orchestrator import DiscoveryAgent
from app.agents.search import DisabledSearchProvider, SearchResult
from app.agents.tools import ToolContext
from app.agents.validation import submit_candidate
from app.crawler.service import RssCrawler
from app.db import get_sessionmaker
from app.models import AgentRun, ArticleEmbedding, CreatorProfile, User
from tests.crawler_helpers import FakeResolver, crawler_settings, make_fetcher
from tests.processing_helpers import BASE_TIME, HashingEmbeddingProvider, add_article, add_brand, fixture_source

EMB_MODEL, EMB_REV = "test/hashing-bow", "test-rev-1"  # the active test version (conftest)
TEST_VERSION_ID = 50
NOW = BASE_TIME + timedelta(days=1)
_EMBEDDER = HashingEmbeddingProvider()

BRAND = "Lumora"  # invented brand name used throughout the agent tests
LAUNCH_TITLE = "Lumora launches creator programme for skincare influencers"
LAUNCH_SUMMARY = ("Lumora said it will recruit 500 beauty creators for its summer sunscreen campaign "
                  "starting in January.")
PAGE_HTML = """<html><head><title>Lumora opens creator applications</title>
<meta name="description" content="Lumora invites beauty creators to apply.">
<meta property="article:published_time" content="2026-12-10T08:00:00Z"></head>
<body><nav>menu</nav><article><h1>Lumora opens creator applications</h1>
<p>Lumora, a skincare start-up, has opened applications for beauty and lifestyle creators who want to join its
paid ambassador programme. The company said selected creators will receive product kits and a fixed fee.</p>
<p>Applications close at the end of January, according to the announcement on the company website.</p>
</article><script>alert('x')</script></body></html>"""


def agent_settings(**overrides) -> AgentSettings:
    values = dict(database_url=os.environ["DATABASE_URL"], llm_provider="mock", search_provider="disabled",
                  agent_respect_robots_txt=False, agent_demand_min_count=1)
    values.update(overrides)
    return AgentSettings(**values)


class Clock:
    """Deterministic monotonic clock: advances `step` seconds per reading."""

    def __init__(self, step: float = 0.0) -> None:
        self.value = 0.0
        self.step = step

    def __call__(self) -> float:
        self.value += self.step
        return self.value


def html_handler(pages: dict[str, tuple[int, str, str]] | None = None) -> Callable[[httpx.Request], httpx.Response]:
    """URL -> (status, content_type, body). Unknown URLs -> 404. Records requested URLs."""
    pages = pages or {}

    def handler(request: httpx.Request) -> httpx.Response:
        handler.requests.append(str(request.url))
        status, ctype, body = pages.get(str(request.url), (404, "text/plain", "not found"))
        return httpx.Response(status, headers={"content-type": ctype}, content=body.encode())

    handler.requests = []
    return handler


def make_agent(script, *, search=None, handler=None, crawler_factory=None, clock=None, **overrides):
    settings = agent_settings(**overrides)
    fetch_settings = crawler_settings(rss_user_agent=settings.agent_user_agent, rss_max_retries=0)
    provider = script if hasattr(script, "complete") else MockProvider(script)
    agent = DiscoveryAgent(
        get_sessionmaker(), settings, provider, search or DisabledSearchProvider(),
        embedding_model=EMB_MODEL, embedding_revision=EMB_REV, now=lambda: NOW,
        monotonic=clock or Clock(), crawler_factory=crawler_factory,
        fetcher_factory=(lambda: make_fetcher(handler or html_handler(), fetch_settings, FakeResolver())),
    )
    return agent, provider


def agent_run_row(settings: AgentSettings | None = None) -> uuid.UUID:
    settings = settings or agent_settings()
    with get_sessionmaker()() as s:
        run = AgentRun(agent_type="outbound_discovery", objective="test", status="running", provider="mock",
                       model="mock-model", search_provider="mock", budgets=settings.budgets(), started_at=NOW)
        s.add(run)
        s.commit()
        return run.id


def tool_context(handler=None, search=None, crawler_factory=None, **overrides) -> ToolContext:
    settings = agent_settings(**overrides)
    fetch_settings = crawler_settings(rss_user_agent=settings.agent_user_agent, rss_max_retries=0)
    return ToolContext(get_sessionmaker(), settings, RunLedger(), search or DisabledSearchProvider(),
                       agent_run_row(settings), EMB_MODEL, EMB_REV, now=lambda: NOW, crawler_factory=crawler_factory,
                       fetcher_factory=lambda: make_fetcher(handler or html_handler(), fetch_settings, FakeResolver()),
                       submitter=submit_candidate)


def make_crawler(handler) -> Callable[[], RssCrawler]:
    return lambda: RssCrawler(get_sessionmaker(), crawler_settings(), fetcher=make_fetcher(handler),
                              now=lambda: datetime.now(UTC))


def add_creator(categories: list[str], *, onboarded: bool = True) -> uuid.UUID:
    with get_sessionmaker()() as s:
        user = User(email=f"creator-{uuid.uuid4().hex[:10]}@example.com", hashed_password="x" * 20)
        s.add(user)
        s.flush()
        s.add(CreatorProfile(user_id=user.id, display_name="Synthetic Creator", categories=categories,
                             audience_size=1000, ig_handle=f"synthetic_{uuid.uuid4().hex[:8]}",
                             onboarding_completed_at=NOW if onboarded else None))
        s.commit()
        return user.id


def embed(article_id: uuid.UUID, text: str) -> None:
    vector = _EMBEDDER.embed([text])[0]
    with get_sessionmaker()() as s:
        s.add(ArticleEmbedding(article_id=article_id, model_name=EMB_MODEL, model_revision=EMB_REV,
                               dimensions=384, embedding=list(vector), input_hash="0" * 64,
                               embedding_version_id=TEST_VERSION_ID, pipeline_version="a1"))
        s.commit()


def launch_fixture(*, with_embedding: bool = False) -> dict:
    """A registered synthetic brand, a beauty creator and one stored article announcing its programme."""
    brand_id = add_brand(BRAND, ["Lumora Skin"], domain="lumora.example.com")
    source_id = fixture_source()
    article_id = add_article(source_id, LAUNCH_TITLE, LAUNCH_SUMMARY, slug="lumora-programme")
    if with_embedding:
        embed(article_id, f"{LAUNCH_TITLE}\n{LAUNCH_SUMMARY}")
    add_creator(["beauty", "lifestyle"])
    return {"brand_id": brand_id, "source_id": source_id, "article_id": article_id}


def candidate_args(brand_id=None, *, ref="A1", excerpt="recruit 500 beauty creators for its summer sunscreen campaign",
                   **overrides) -> dict:
    candidate = {
        "brand_id": str(brand_id) if brand_id else None,
        "title": "Lumora recruits beauty creators for a summer sunscreen campaign",
        "observed_fact": "Lumora said it will recruit 500 beauty creators for its summer sunscreen campaign.",
        "signal_type": "public_creator_recruitment",
        "opportunity_hypothesis": "Beauty creators may be able to apply to the programme.",
        "relevant_creator_categories": ["beauty"],
        "evidence": [{"ref": ref, "excerpt": excerpt, "supports": "the recruitment announcement"}],
    }
    candidate.update(overrides)
    return {k: v for k, v in candidate.items() if v is not None}


def happy_script(brand_id) -> list:
    return [
        call("get_creator_demand", reason="what creators need"),
        call("search_articles", query="beauty creators campaign", limit=5),
        call("search_brands", query=BRAND),
        call("submit_discovery_candidate", candidate=candidate_args(brand_id)),
    ]


def search_result(url: str, title: str = "Lumora opens creator applications",
                  snippet: str = "Lumora invites beauty creators to apply") -> SearchResult:
    return SearchResult(title=title, url=url, snippet=snippet, domain=httpx.URL(url).host)
