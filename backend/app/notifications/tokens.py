"""Scoped, stateless unsubscribe tokens. The token authorizes exactly one thing: turning OFF digest email for the
user it names. It carries no session, grants no read access and cannot be used as an access token (distinct
audience and scope). Unsubscribing is idempotent, so the token needs no single-use bookkeeping."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

import jwt

SCOPE = "digest_email_unsubscribe"
AUDIENCE = "sponsorship-intel-unsubscribe"
ISSUER = "sponsorship-intel"


def make_unsubscribe_token(secret: str, user_id: uuid.UUID, now: datetime | None = None) -> str:
    iat = int((now or datetime.now(UTC)).timestamp())
    return jwt.encode({"sub": str(user_id), "scope": SCOPE, "aud": AUDIENCE, "iss": ISSUER, "iat": iat}, secret,
                      algorithm="HS256")


def read_unsubscribe_token(secret: str, token: str) -> uuid.UUID | None:
    try:
        claims = jwt.decode(token, secret, algorithms=["HS256"], audience=AUDIENCE, issuer=ISSUER,
                            options={"require": ["sub", "scope", "aud", "iss", "iat"]})
        if claims.get("scope") != SCOPE:
            return None
        return uuid.UUID(claims["sub"])
    except (jwt.InvalidTokenError, ValueError, TypeError):
        return None
