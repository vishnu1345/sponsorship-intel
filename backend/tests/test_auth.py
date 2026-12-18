import uuid
from datetime import UTC, datetime, timedelta

import jwt
import pytest
from sqlalchemy import select

from app.config import Settings, get_settings
from app.db import get_sessionmaker
from app.models import User
from app.security import create_access_token, hash_password, verify_password

from .conftest import PASSWORD, csrf_headers, login, register_and_login, signup


def _set_cookie_headers(resp) -> list[str]:
    return resp.headers.get_list("set-cookie")


# --- signup -----------------------------------------------------------------------


def test_signup_success_returns_201_and_safe_body(client):
    resp = signup(client, "  Alice@Example.COM ")
    assert resp.status_code == 201
    body = resp.json()
    assert set(body) == {"id", "email", "onboarding_completed", "is_admin"}
    assert body["email"] == "alice@example.com"
    assert body["onboarding_completed"] is False
    uuid.UUID(body["id"])
    assert "hashed_password" not in resp.text and "argon2" not in resp.text


def test_signup_duplicate_email_returns_409(client):
    assert signup(client, "bob@example.com").status_code == 201
    resp = signup(client, "BOB@example.com")  # same after normalization
    assert resp.status_code == 409
    assert resp.json() == {"detail": "Email already registered"}


@pytest.mark.parametrize(
    "payload",
    [
        {"email": "not-an-email", "password": PASSWORD},
        {"email": "a@example.com", "password": "short-password"},  # 14 chars
        {"email": "a@example.com", "password": "x" * 1025},
        {"email": "a@example.com"},
        {"password": PASSWORD},
        {"email": "a@example.com", "password": PASSWORD, "is_active": False},
        {"email": "a@example.com", "password": PASSWORD, "id": str(uuid.uuid4())},
    ],
)
def test_signup_invalid_input_returns_422(client, payload):
    resp = signup_raw = client.post("/auth/signup", json=payload)
    assert resp.status_code == 422
    # Rejected values (e.g. passwords) are never reflected back.
    if "password" in payload:
        assert payload["password"] not in signup_raw.text


def test_signup_accepts_long_passphrase(client):
    passphrase = "a very long passphrase with spaces and ünïcødé " * 10
    assert signup(client, "long@example.com", passphrase).status_code == 201
    assert login(client, "long@example.com", passphrase).status_code == 200


# --- password hashing ---------------------------------------------------------------


def test_password_is_stored_as_argon2id_hash(client):
    signup(client, "hash@example.com")
    with get_sessionmaker()() as db:
        user = db.scalars(select(User).where(User.email == "hash@example.com")).one()
    assert user.hashed_password.startswith("$argon2id$")
    assert PASSWORD not in user.hashed_password
    assert verify_password(PASSWORD, user.hashed_password)[0] is True
    assert verify_password(PASSWORD + "x", user.hashed_password)[0] is False


def test_hashes_are_salted():
    assert hash_password(PASSWORD) != hash_password(PASSWORD)


# --- login ---------------------------------------------------------------------------


def test_login_success_sets_hardened_cookies(client):
    signup(client, "carol@example.com")
    resp = login(client, "CAROL@example.com")
    assert resp.status_code == 200
    assert set(resp.json()) == {"id", "email", "onboarding_completed", "is_admin"}
    assert resp.headers["cache-control"] == "no-store"

    cookies = {c.split("=", 1)[0]: c for c in _set_cookie_headers(resp)}
    access, csrf = cookies["si_access"], cookies["si_csrf"]
    for c in (access, csrf):
        assert "Path=/" in c
        assert "SameSite=lax" in c
        assert "Max-Age=86400" in c
        assert "Secure" not in c  # AUTH_COOKIE_SECURE=false in tests (local HTTP dev only)
    assert "HttpOnly" in access
    assert "HttpOnly" not in csrf  # must be readable by same-origin JS

    claims = jwt.decode(
        client.cookies.get("si_access"),
        get_settings().jwt_secret,
        algorithms=["HS256"],
        audience=get_settings().jwt_audience,
    )
    assert claims["sub"] == resp.json()["id"]
    assert {"iat", "exp", "iss", "aud", "csrf"} <= set(claims)
    assert claims["exp"] - claims["iat"] == 24 * 3600


@pytest.mark.parametrize(
    ("email", "password"),
    [("dave@example.com", "wrong password but long"), ("nobody@example.com", PASSWORD)],
)
def test_login_failure_is_generic_401(client, email, password):
    signup(client, "dave@example.com")
    resp = login(client, email, password)
    assert resp.status_code == 401
    assert resp.json() == {"detail": "Invalid email or password"}
    assert not _set_cookie_headers(resp)


def test_login_inactive_user_returns_401(client):
    signup(client, "inactive@example.com")
    with get_sessionmaker()() as db:
        db.scalars(select(User).where(User.email == "inactive@example.com")).one().is_active = False
        db.commit()
    assert login(client, "inactive@example.com").status_code == 401


# --- protected endpoint & JWT validation -------------------------------------------------


def _token(user_id, **overrides):
    s = get_settings()
    now = datetime.now(UTC)
    payload = {
        "sub": str(user_id),
        "iat": now,
        "exp": now + timedelta(hours=1),
        "iss": s.jwt_issuer,
        "aud": s.jwt_audience,
        "csrf": "0" * 64,
    }
    payload.update(overrides)
    payload = {k: v for k, v in payload.items() if v is not None}
    return jwt.encode(payload, s.jwt_secret, algorithm="HS256")


def test_users_me_with_cookie(client):
    user = register_and_login(client, "erin@example.com")
    resp = client.get("/users/me")
    assert resp.status_code == 200
    assert resp.json() == {"id": user["id"], "email": "erin@example.com", "onboarding_completed": False, "is_admin": False}


def test_users_me_with_bearer_header(make_client):
    user = register_and_login(make_client(), "frank@example.com")
    resp = make_client().get("/users/me", headers={"Authorization": f"Bearer {_token(user['id'])}"})
    assert resp.status_code == 200
    assert resp.json()["email"] == "frank@example.com"


def test_users_me_missing_auth_returns_401(client):
    resp = client.get("/users/me")
    assert resp.status_code == 401
    assert resp.json() == {"detail": "Not authenticated"}


@pytest.mark.parametrize(
    "make_token",
    [
        lambda uid: "not-a-jwt",
        lambda uid: _token(uid, exp=datetime.now(UTC) - timedelta(seconds=1)),  # expired
        lambda uid: _token(uid, aud="someone-else"),
        lambda uid: _token(uid, iss="evil-issuer"),
        lambda uid: _token(uid, exp=None),  # missing required claim
        lambda uid: _token(uid, csrf=None),
        lambda uid: _token(uid, sub="not-a-uuid"),
        lambda uid: _token(uuid.uuid4()),  # unknown user
        lambda uid: jwt.encode({"sub": str(uid)}, "x" * 40, algorithm="HS256"),  # wrong key
        lambda uid: jwt.encode(
            {"sub": str(uid), "iat": 0, "exp": 9999999999, "iss": "sponsorship-intel",
             "aud": "sponsorship-intel-web", "csrf": "0"}, None, algorithm="none"
        ),
    ],
    ids=["garbage", "expired", "audience", "issuer", "no-exp", "no-csrf", "bad-sub",
         "unknown-user", "wrong-key", "alg-none"],
)
@pytest.mark.parametrize("transport", ["cookie", "bearer"])
def test_users_me_invalid_tokens_return_401(make_client, make_token, transport):
    user = register_and_login(make_client(), "gina@example.com")
    token = make_token(user["id"])
    c = make_client()
    if transport == "cookie":
        c.cookies.set("si_access", token)
        resp = c.get("/users/me")
    else:
        resp = c.get("/users/me", headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code == 401


def test_expired_token_from_create_access_token_is_rejected(client):
    user = register_and_login(client, "hal@example.com")
    token = create_access_token(
        get_settings(), uuid.UUID(user["id"]), "csrf",
        now=datetime.now(UTC) - timedelta(days=2), expires_in=timedelta(days=1),
    )
    resp = client.get("/users/me", headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code == 401


def test_deactivated_user_token_is_rejected(client):
    register_and_login(client, "ivy@example.com")
    with get_sessionmaker()() as db:
        db.scalars(select(User).where(User.email == "ivy@example.com")).one().is_active = False
        db.commit()
    assert client.get("/users/me").status_code == 401


# --- logout ---------------------------------------------------------------------------


def test_logout_clears_cookies(client):
    register_and_login(client, "jack@example.com")
    old_token = client.cookies.get("si_access")
    resp = client.post("/auth/logout", headers=csrf_headers(client))
    assert resp.status_code == 204
    cleared = _set_cookie_headers(resp)
    assert any(c.startswith("si_access=") and "Max-Age=0" in c for c in cleared)
    assert any(c.startswith("si_csrf=") and "Max-Age=0" in c for c in cleared)
    assert client.get("/users/me").status_code == 401

    # Documented limitation: clearing the cookie does not revoke an issued JWT.
    still_valid = client.get("/users/me", headers={"Authorization": f"Bearer {old_token}"})
    assert still_valid.status_code == 200


def test_logout_requires_csrf_for_valid_session(client):
    register_and_login(client, "kim@example.com")
    assert client.post("/auth/logout").status_code == 403
    assert client.get("/users/me").status_code == 200  # still logged in


def test_logout_without_session_is_noop_204(client):
    assert client.post("/auth/logout").status_code == 204


# --- CSRF / trusted origins -----------------------------------------------------------------


def test_csrf_missing_or_wrong_token_is_rejected(client):
    register_and_login(client, "leo@example.com")
    assert client.post("/notes", json={"content": "x"}).status_code == 403
    assert client.post("/notes", json={"content": "x"}, headers={"X-CSRF-Token": "forged"}).status_code == 403


def test_csrf_token_from_another_session_is_rejected(make_client):
    a, b = make_client(), make_client()
    register_and_login(a, "mia@example.com")
    register_and_login(b, "ned@example.com")
    resp = a.post("/notes", json={"content": "x"}, headers=csrf_headers(b))
    assert resp.status_code == 403


def test_csrf_tossed_cookie_does_not_validate(client):
    """An attacker who can plant a si_csrf cookie still cannot match the JWT-bound digest."""
    register_and_login(client, "ola@example.com")
    client.cookies.set("si_csrf", "attacker-chosen")
    resp = client.post("/notes", json={"content": "x"}, headers={"X-CSRF-Token": "attacker-chosen"})
    assert resp.status_code == 403


def test_csrf_valid_token_and_trusted_origin_succeeds(client):
    register_and_login(client, "pat@example.com")
    headers = {**csrf_headers(client), "Origin": "http://localhost:3000"}
    assert client.post("/notes", json={"content": "ok"}, headers=headers).status_code == 201


@pytest.mark.parametrize(
    "headers",
    [{"Origin": "https://evil.example"}, {"Origin": "null"}, {"Referer": "https://evil.example/page"}],
)
def test_untrusted_origin_is_rejected_even_with_token(client, headers):
    register_and_login(client, "quinn@example.com")
    resp = client.post("/notes", json={"content": "x"}, headers={**csrf_headers(client), **headers})
    assert resp.status_code == 403
    assert resp.json() == {"detail": "Untrusted origin"}


def test_untrusted_origin_cannot_login_or_signup(client):
    evil = {"Origin": "https://evil.example"}
    assert client.post("/auth/signup", json={"email": "r@example.com", "password": PASSWORD}, headers=evil).status_code == 403
    signup(client, "r@example.com")
    assert client.post("/auth/login", json={"email": "r@example.com", "password": PASSWORD}, headers=evil).status_code == 403


def test_bearer_auth_does_not_need_csrf_token(make_client):
    user = register_and_login(make_client(), "sam@example.com")
    c = make_client()
    resp = c.post("/notes", json={"content": "api"}, headers={"Authorization": f"Bearer {_token(user['id'])}"})
    assert resp.status_code == 201


# --- rate limiting -------------------------------------------------------------------------


def test_login_rate_limit_returns_429(client, monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "auth_rate_limit_max", 3)
    signup(client, "tom@example.com")  # separate bucket (per path)
    for _ in range(3):
        assert login(client, "tom@example.com", "wrong password but long").status_code == 401
    resp = login(client, "tom@example.com")
    assert resp.status_code == 429
    assert int(resp.headers["retry-after"]) >= 1


def test_spoofed_forwarded_for_is_ignored_by_default(client, monkeypatch):
    monkeypatch.setattr(get_settings(), "auth_rate_limit_max", 2)
    statuses = [
        client.post("/auth/signup", json={"email": f"s{i}@example.com", "password": PASSWORD},
                    headers={"X-Forwarded-For": f"203.0.113.{i}"}).status_code
        for i in range(3)
    ]
    assert statuses == [201, 201, 429]


def test_login_is_limited_per_account_even_from_new_addresses(client, monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "auth_rate_limit_max", 3)
    monkeypatch.setattr(settings, "trust_proxy_headers", True)  # every request "new IP"
    signup(client, "victim@example.com")
    statuses = [
        client.post("/auth/login", json={"email": "victim@example.com", "password": "wrong password but long"},
                    headers={"X-Forwarded-For": f"198.51.100.{i}"}).status_code
        for i in range(4)
    ]
    assert statuses == [401, 401, 401, 429]


# --- settings guards -----------------------------------------------------------------------


def test_production_refuses_insecure_cookies():
    with pytest.raises(ValueError, match="AUTH_COOKIE_SECURE"):
        Settings(
            environment="production", database_url="postgresql://x", jwt_secret="s" * 40,
            auth_cookie_secure=False, trusted_origins="https://app.example",
        )


def test_placeholder_or_short_jwt_secret_is_rejected():
    with pytest.raises(ValueError):
        Settings(database_url="postgresql://x", jwt_secret="short")
