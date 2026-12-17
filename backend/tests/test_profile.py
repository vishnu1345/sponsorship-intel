"""Creator profile / onboarding API."""

import threading
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import func, select, text

from app.db import get_engine, get_sessionmaker
from app.legal import CURRENT_TERMS_VERSION
from app.models import CreatorProfile, User
from app.taxonomy import CATEGORY_IDS

from .conftest import csrf_headers, register_and_login


def valid_body(**overrides) -> dict:
    body = {
        "display_name": "  Ada Creates  ",
        "categories": ["technology", "education"],
        "audience_size": 12500,
        "ig_handle": "  @Ada.Creates_ ",
        "accept_terms": True,
        "terms_version": CURRENT_TERMS_VERSION,
    }
    body.update(overrides)
    return {k: v for k, v in body.items() if v is not ...}


def post_profile(client, body):
    return client.post("/users/profile", json=body, headers=csrf_headers(client))


def profile_count(user_id: str) -> int:
    with get_sessionmaker()() as db:
        return db.scalar(
            select(func.count()).select_from(CreatorProfile).where(CreatorProfile.user_id == uuid.UUID(user_id))
        )


# --- authentication / initial state ---------------------------------------------------


def test_profile_endpoints_require_authentication(client):
    assert client.get("/users/profile").status_code == 401
    assert client.post("/users/profile", json=valid_body()).status_code == 401


def test_new_user_has_incomplete_onboarding(client):
    user = register_and_login(client, "new@example.com")
    assert user["onboarding_completed"] is False
    assert client.get("/users/me").json()["onboarding_completed"] is False
    resp = client.get("/users/profile")
    assert resp.status_code == 404
    assert resp.json() == {"detail": "Creator profile not found"}


def test_reference_endpoints_are_public(client):
    cats = client.get("/taxonomy/categories").json()
    assert {c["id"] for c in cats} == CATEGORY_IDS
    assert {"id": "health_wellness", "label": "Health & Wellness"} in cats
    legal = client.get("/legal/current").json()
    assert legal == {
        "terms_version": CURRENT_TERMS_VERSION,
        "placeholder": True,
        "terms_path": "/legal/terms",
        "privacy_path": "/legal/privacy",
    }


# --- create ------------------------------------------------------------------------------


def test_create_profile_completes_onboarding(client):
    user = register_and_login(client, "ada@example.com")
    before = datetime.now(UTC)
    resp = post_profile(client, valid_body())
    assert resp.status_code == 201, resp.text
    body = resp.json()
    assert body["display_name"] == "Ada Creates"
    assert body["categories"] == ["technology", "education"]
    assert body["audience_size"] == 12500
    assert body["ig_handle"] == "ada.creates_"  # trimmed, '@' removed, lowercased
    assert body["data_source"] == "self_reported" and body["instagram_verified"] is False
    assert body["terms_version"] == CURRENT_TERMS_VERSION
    assert "user_id" not in body and "id" not in body
    completed = datetime.fromisoformat(body["onboarding_completed_at"])
    assert before - timedelta(seconds=5) <= completed <= datetime.now(UTC) + timedelta(seconds=5)
    assert datetime.fromisoformat(body["terms_accepted_at"]) == completed

    assert client.get("/users/me").json()["onboarding_completed"] is True
    assert client.get("/users/profile").json() == body
    assert profile_count(user["id"]) == 1


@pytest.mark.parametrize(
    "overrides",
    [{"accept_terms": ...}, {"accept_terms": False}, {"accept_terms": None}],
    ids=["missing", "false", "null"],
)
def test_initial_onboarding_without_terms_returns_400(client, overrides):
    user = register_and_login(client, "noterms@example.com")
    resp = post_profile(client, valid_body(**overrides))
    assert resp.status_code == 400
    assert "terms" in resp.json()["detail"].lower()
    assert profile_count(user["id"]) == 0
    assert client.get("/users/me").json()["onboarding_completed"] is False
    with get_sessionmaker()() as db:
        assert db.get(User, uuid.UUID(user["id"])).terms_accepted_at is None


@pytest.mark.parametrize("version", ["v0-old", "", ...], ids=["outdated", "empty", "missing"])
def test_unsupported_terms_version_returns_400(client, version):
    user = register_and_login(client, "oldterms@example.com")
    resp = post_profile(client, valid_body(terms_version=version))
    assert resp.status_code == 400
    assert profile_count(user["id"]) == 0


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("display_name", ""),
        ("display_name", "   "),
        ("display_name", "x" * 101),
        ("display_name", "bad\x00name"),
        ("categories", []),
        ("categories", ["technology", "technology"]),
        ("categories", ["Technology"]),  # ids only, not labels
        ("categories", ["crypto-scams"]),
        ("categories", "technology"),
        ("audience_size", -1),
        ("audience_size", 2_147_483_648),
        ("audience_size", 10.5),
        ("audience_size", "1000"),
        ("audience_size", True),
        ("audience_size", None),
        ("ig_handle", ""),
        ("ig_handle", "@"),
        ("ig_handle", "a" * 31),
        ("ig_handle", "has space"),
        ("ig_handle", "dash-name"),
        ("ig_handle", ".leading"),
        ("ig_handle", "trailing."),
        ("ig_handle", "double..dot"),
        ("ig_handle", "émoji"),
        ("ig_handle", "@@double"),
    ],
)
def test_invalid_profile_fields_return_422(client, field, value):
    user = register_and_login(client, "invalid@example.com")
    resp = post_profile(client, valid_body(**{field: value}))
    assert resp.status_code == 422, resp.text
    assert any(err["loc"][-1] == field or err["loc"][1] == field for err in resp.json()["detail"])
    assert profile_count(user["id"]) == 0


@pytest.mark.parametrize(
    ("handle", "expected"),
    [("@Creator_1", "creator_1"), ("  x  ", "x"), ("a.b_c.9", "a.b_c.9"), ("A" * 30, "a" * 30)],
)
def test_ig_handle_normalization(client, handle, expected):
    register_and_login(client, f"h{abs(hash(handle))}@example.com")
    resp = post_profile(client, valid_body(ig_handle=handle))
    assert resp.status_code == 201, resp.text
    assert resp.json()["ig_handle"] == expected


def test_audience_size_bounds_accepted(client):
    register_and_login(client, "bounds@example.com")
    assert post_profile(client, valid_body(audience_size=0)).status_code == 201
    assert post_profile(client, valid_body(audience_size=2_147_483_647)).json()["audience_size"] == 2_147_483_647


def test_ig_handle_is_not_globally_unique(make_client):
    a, b = make_client(), make_client()
    register_and_login(a, "a1@example.com")
    register_and_login(b, "b1@example.com")
    assert post_profile(a, valid_body(ig_handle="same.handle")).status_code == 201
    assert post_profile(b, valid_body(ig_handle="same.handle")).status_code == 201


# --- update / idempotency ------------------------------------------------------------------


def test_repeated_submissions_update_instead_of_duplicating(client):
    user = register_and_login(client, "repeat@example.com")
    first = post_profile(client, valid_body())
    second = post_profile(client, valid_body())
    third = post_profile(client, valid_body(display_name="Renamed"))
    assert (first.status_code, second.status_code, third.status_code) == (201, 200, 200)
    assert profile_count(user["id"]) == 1
    assert client.get("/users/profile").json()["display_name"] == "Renamed"


def test_concurrent_initial_submissions_create_one_profile(make_client):
    clients = [make_client() for _ in range(4)]
    user = register_and_login(clients[0], "race@example.com")
    cookies = dict(clients[0].cookies)
    for c in clients[1:]:
        for k, v in cookies.items():
            c.cookies.set(k, v)
    results: list[int] = []
    barrier = threading.Barrier(len(clients))

    def submit(c):
        barrier.wait()
        results.append(post_profile(c, valid_body()).status_code)

    threads = [threading.Thread(target=submit, args=(c,)) for c in clients]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sorted(results) == [200, 200, 200, 201]
    assert profile_count(user["id"]) == 1


def test_update_preserves_completion_timestamp_and_terms(client):
    register_and_login(client, "keep@example.com")
    created = post_profile(client, valid_body()).json()
    # Updates do not require terms again.
    resp = post_profile(
        client,
        valid_body(display_name="New Name", categories=["gaming"], audience_size=99,
                   ig_handle="new_handle", accept_terms=..., terms_version=...),
    )
    assert resp.status_code == 200, resp.text
    updated = resp.json()
    assert updated["display_name"] == "New Name"
    assert updated["categories"] == ["gaming"]
    assert updated["audience_size"] == 99
    assert updated["ig_handle"] == "new_handle"
    assert updated["onboarding_completed_at"] == created["onboarding_completed_at"]
    assert updated["terms_accepted_at"] == created["terms_accepted_at"]
    assert updated["created_at"] == created["created_at"]
    assert updated["updated_at"] >= created["updated_at"]


def test_update_with_false_terms_keeps_existing_acceptance(client):
    register_and_login(client, "keepterms@example.com")
    created = post_profile(client, valid_body()).json()
    resp = post_profile(client, valid_body(accept_terms=False))
    assert resp.status_code == 200
    assert resp.json()["terms_accepted_at"] == created["terms_accepted_at"]


def test_invalid_update_leaves_profile_unchanged(client):
    register_and_login(client, "atomic@example.com")
    created = post_profile(client, valid_body()).json()
    assert post_profile(client, valid_body(display_name="New", ig_handle="bad handle")).status_code == 422
    assert client.get("/users/profile").json() == created


def test_profile_post_requires_csrf(client):
    register_and_login(client, "csrf@example.com")
    assert client.post("/users/profile", json=valid_body()).status_code == 403
    assert client.post(
        "/users/profile", json=valid_body(), headers={**csrf_headers(client), "Origin": "https://evil.example"}
    ).status_code == 403


# --- server-assigned fields / ownership ---------------------------------------------------------


@pytest.mark.parametrize(
    "extra",
    [
        {"user_id": str(uuid.uuid4())},
        {"id": str(uuid.uuid4())},
        {"onboarding_completed_at": "2000-01-01T00:00:00Z"},
        {"terms_accepted_at": "2000-01-01T00:00:00Z"},
        {"created_at": "2000-01-01T00:00:00Z"},
        {"instagram_verified": True},
    ],
)
def test_server_assigned_fields_cannot_be_supplied(client, extra):
    user = register_and_login(client, "forbid@example.com")
    resp = post_profile(client, {**valid_body(), **extra})
    assert resp.status_code == 422
    assert profile_count(user["id"]) == 0


def test_users_cannot_read_or_modify_another_creators_profile(make_client):
    alice, bob = make_client(), make_client()
    alice_user = register_and_login(alice, "alice@example.com")
    bob_user = register_and_login(bob, "bob@example.com")
    alice_profile = post_profile(alice, valid_body(display_name="Alice")).json()

    # Bob has no way to address Alice's profile; his requests only ever touch his own.
    assert bob.get("/users/profile").status_code == 404
    assert bob.get("/users/me").json()["onboarding_completed"] is False

    # Attempting to claim Alice's profile via the body is rejected...
    resp = post_profile(bob, {**valid_body(display_name="Hijack"), "user_id": alice_user["id"]})
    assert resp.status_code == 422
    # ...and a normal submission creates Bob's own profile, leaving Alice's untouched.
    assert post_profile(bob, valid_body(display_name="Bob")).status_code == 201
    assert alice.get("/users/profile").json() == alice_profile
    assert bob.get("/users/profile").json()["display_name"] == "Bob"
    assert profile_count(alice_user["id"]) == 1 and profile_count(bob_user["id"]) == 1


# --- database constraints (backstops) -----------------------------------------------------------


def test_database_enforces_one_profile_per_user(client):
    user = register_and_login(client, "dbuniq@example.com")
    post_profile(client, valid_body())
    with pytest.raises(Exception, match="uq_creator_profiles_user_id"):
        with get_engine().begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO creator_profiles (id, user_id, display_name, categories, audience_size, ig_handle) "
                    "VALUES (gen_random_uuid(), :u, 'Dup', ARRAY['other'], 1, 'dup')"
                ),
                {"u": user["id"]},
            )


@pytest.mark.parametrize(
    ("column_sql", "constraint"),
    [
        ("'X', ARRAY['other'], -1, 'ok'", "ck_creator_profiles_audience_size_nonneg"),
        ("'X', ARRAY[]::text[], 1, 'ok'", "ck_creator_profiles_categories_nonempty"),
        ("'', ARRAY['other'], 1, 'ok'", "ck_creator_profiles_display_name_length"),
        ("'X', ARRAY['other'], 1, 'Bad Handle'", "ck_creator_profiles_ig_handle_format"),
    ],
)
def test_database_check_constraints(client, column_sql, constraint):
    user = register_and_login(client, "dbcheck@example.com")
    with pytest.raises(Exception, match=constraint):
        with get_engine().begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO creator_profiles (id, user_id, display_name, categories, audience_size, ig_handle) "
                    f"VALUES (gen_random_uuid(), :u, {column_sql})"
                ),
                {"u": user["id"]},
            )


def test_deleting_user_cascades_to_profile(client):
    user = register_and_login(client, "cascade@example.com")
    post_profile(client, valid_body())
    with get_sessionmaker()() as db:
        db.delete(db.get(User, uuid.UUID(user["id"])))
        db.commit()
    assert profile_count(user["id"]) == 0
