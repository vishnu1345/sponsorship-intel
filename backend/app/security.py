"""Password hashing (Argon2id via pwdlib) and JWT access tokens (PyJWT)."""

import hashlib
import hmac
import secrets
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import jwt
from pwdlib import PasswordHash
from pwdlib.hashers.argon2 import Argon2Hasher

from app.config import Settings

# Argon2Hasher uses the Argon2id variant with argon2-cffi's RFC 9106 low-memory defaults.
password_hasher = PasswordHash((Argon2Hasher(),))

# Verified against when the email is unknown, so failed logins take similar time
# whether or not the account exists.
_DUMMY_HASH = password_hasher.hash(secrets.token_urlsafe(32))

REQUIRED_CLAIMS = ["sub", "iat", "exp", "iss", "aud", "csrf"]


def hash_password(password: str) -> str:
    return password_hasher.hash(password)


def verify_password(password: str, hashed: str | None) -> tuple[bool, str | None]:
    """Return (valid, updated_hash). updated_hash is set when parameters changed."""
    if hashed is None:
        password_hasher.verify(password, _DUMMY_HASH)
        return False, None
    return password_hasher.verify_and_update(password, hashed)


def new_csrf_token() -> str:
    return secrets.token_urlsafe(32)


def csrf_token_digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def csrf_token_matches(token: str, digest: str) -> bool:
    return hmac.compare_digest(csrf_token_digest(token), digest)


def create_access_token(
    settings: Settings,
    user_id: uuid.UUID,
    csrf_token: str,
    *,
    now: datetime | None = None,
    expires_in: timedelta | None = None,
) -> str:
    issued = now or datetime.now(UTC)
    payload: dict[str, Any] = {
        "sub": str(user_id),
        "iat": issued,
        "exp": issued + (expires_in or timedelta(minutes=settings.jwt_expire_minutes)),
        "iss": settings.jwt_issuer,
        "aud": settings.jwt_audience,
        # Binds the CSRF token to this session: only its SHA-256 digest is stored.
        "csrf": csrf_token_digest(csrf_token),
    }
    return jwt.encode(payload, settings.jwt_secret, algorithm=settings.jwt_algorithm)


def decode_access_token(settings: Settings, token: str) -> dict[str, Any]:
    """Verify signature, algorithm, exp/iat, issuer, audience and required claims.
    Raises jwt.InvalidTokenError on any problem."""
    return jwt.decode(
        token,
        settings.jwt_secret,
        algorithms=[settings.jwt_algorithm],  # pinned: no "none", no algorithm confusion
        audience=settings.jwt_audience,
        issuer=settings.jwt_issuer,
        options={"require": REQUIRED_CLAIMS, "verify_signature": True},
    )
