"""Test setup: an isolated PostgreSQL database, migrated with Alembic.

TEST_DATABASE_URL must point at a database whose name ends in `_test`; it is created
if missing and its tables are truncated before every test. The application's
DATABASE_URL is overridden so tests can never touch the development database.
"""

import os
import secrets
from collections.abc import Iterator
from urllib.parse import urlsplit

import pytest

_test_url = os.environ.get("TEST_DATABASE_URL")
if not _test_url:
    raise pytest.UsageError(
        "TEST_DATABASE_URL is not set. Point it at an isolated database ending in '_test', "
        "e.g. postgresql://user:pass@localhost:5432/sponsorship_intel_test"
    )
_test_db_name = urlsplit(_test_url).path.lstrip("/")
if not _test_db_name.endswith("_test"):
    raise pytest.UsageError(f"Refusing to run: test database name must end in '_test' (got {_test_db_name!r})")

# Must happen before the app (and its cached settings/engine) is imported.
os.environ["DATABASE_URL"] = _test_url
os.environ["ENVIRONMENT"] = "test"
os.environ.setdefault("JWT_SECRET", secrets.token_urlsafe(48))  # random per run, never hardcoded
os.environ["AUTH_COOKIE_SECURE"] = "false"  # TestClient talks plain HTTP
os.environ["TRUSTED_ORIGINS"] = "http://testserver,http://localhost:3000"
os.environ["AUTH_RATE_LIMIT_MAX"] = "0"  # disabled except in the dedicated test
os.environ["TRUST_PROXY_HEADERS"] = "false"
ADMIN_KEY = secrets.token_urlsafe(48)  # random per run; never a real deployment key
os.environ["ADMIN_API_KEY"] = ADMIN_KEY

from alembic import command  # noqa: E402
from alembic.config import Config  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import create_engine, text  # noqa: E402

from app.db import get_engine, normalize_database_url  # noqa: E402
from app.rate_limit import limiter  # noqa: E402

BACKEND_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _ensure_database() -> None:
    parts = urlsplit(normalize_database_url(_test_url))
    admin_url = parts._replace(path="/postgres").geturl()
    engine = create_engine(admin_url, isolation_level="AUTOCOMMIT")
    with engine.connect() as conn:
        exists = conn.scalar(text("SELECT 1 FROM pg_database WHERE datname = :n"), {"n": _test_db_name})
        if not exists:
            conn.execute(text(f'CREATE DATABASE "{_test_db_name}"'))
    engine.dispose()


@pytest.fixture(scope="session", autouse=True)
def _migrated_database() -> Iterator[None]:
    _ensure_database()
    cfg = Config(os.path.join(BACKEND_DIR, "alembic.ini"))
    cfg.attributes["database_url"] = _test_url
    command.upgrade(cfg, "head")
    yield
    get_engine().dispose()


@pytest.fixture(autouse=True)
def _clean_state() -> Iterator[None]:
    with get_engine().begin() as conn:
        conn.execute(text(
            "TRUNCATE creator_profiles, notes, users, brand_aliases, brand_classifications, brands, "
            "source_industries, articles, crawl_runs, source_crawl_state, sources, article_embeddings, "
            "article_duplicate_links, article_entities, article_brands, events, event_articles, "
            "discovery_evidence, discovery_candidates, agent_tool_calls, agent_runs, "
            "brand_niches, niches, brand_embeddings, niche_embeddings, event_embeddings, event_intent_scores, "
            "creator_niches, creator_embeddings, leads, lead_feedback, matching_runs "
            "RESTART IDENTITY CASCADE"
        ))
        # brand_taxonomy_terms is migration-managed reference data: never truncated.
        # embedding_versions: back to the migration's rows, plus the deterministic test version (the hashing
        # embedder of tests/processing_helpers.py) as the ACTIVE one, so tests never need a real model.
        conn.execute(text("DELETE FROM embedding_versions WHERE id NOT IN (1, 2)"))
        conn.execute(text("UPDATE embedding_versions SET status = 'retired', retired_at = now() WHERE id = 1"))
        conn.execute(text("UPDATE embedding_versions SET status = 'candidate', activated_at = NULL, retired_at = NULL, "
                          "duplicate_similarity_threshold = NULL, event_similarity_threshold = NULL WHERE id = 2"))
        conn.execute(text(
            "INSERT INTO embedding_versions (id, key, model_name, model_revision, dimensions, status, "
            "duplicate_similarity_threshold, event_similarity_threshold, activated_at, notes) "
            "VALUES (50, 'test-hashing', 'test/hashing-bow', 'test-rev-1', 384, 'active', 0.95, 0.75, now(), "
            "'deterministic test double')"))
    limiter.reset()
    yield


@pytest.fixture(autouse=True)
def _no_external_network(monkeypatch) -> Iterator[None]:
    """Tests must never reach the internet: Python-level socket connects to public addresses
    fail loudly. (The database driver, libpq, uses its own sockets and is unaffected.)
    Nor the live article-processor: query embeddings in tests come from in-process test doubles."""
    monkeypatch.setenv("QUERY_EMBEDDING_URL", "")
    import ipaddress
    import socket

    real_connect = socket.socket.connect

    def guarded_connect(self, address):
        host = address[0] if isinstance(address, tuple) else None
        if host is not None:
            try:
                ip = ipaddress.ip_address(host.split("%", 1)[0])
            except ValueError:
                ip = None
            if ip is not None and ip.is_global:
                raise RuntimeError(f"test attempted an external network connection to {host}")
        return real_connect(self, address)

    monkeypatch.setattr(socket.socket, "connect", guarded_connect)
    yield


@pytest.fixture
def make_client() -> Iterator:
    from app.main import app

    clients: list[TestClient] = []

    def _make() -> TestClient:
        c = TestClient(app)
        clients.append(c)
        return c

    yield _make
    for c in clients:
        c.close()


@pytest.fixture
def client(make_client) -> TestClient:
    return make_client()


PASSWORD = "correct horse battery staple"  # 28 chars, test-only fixture value


def signup(client: TestClient, email: str, password: str = PASSWORD):
    return client.post("/auth/signup", json={"email": email, "password": password})


def login(client: TestClient, email: str, password: str = PASSWORD):
    return client.post("/auth/login", json={"email": email, "password": password})


def register_and_login(client: TestClient, email: str) -> dict:
    assert signup(client, email).status_code == 201
    resp = login(client, email)
    assert resp.status_code == 200
    return resp.json()


def csrf_headers(client: TestClient) -> dict[str, str]:
    return {"X-CSRF-Token": client.cookies.get("si_csrf") or ""}


def admin_headers(key: str | None = None) -> dict[str, str]:
    return {"X-Admin-API-Key": ADMIN_KEY if key is None else key}
