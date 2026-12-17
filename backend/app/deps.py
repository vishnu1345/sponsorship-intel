"""Reusable dependencies: authentication and CSRF protection."""

import logging
import uuid
from dataclasses import dataclass
from typing import Annotated, Literal
from urllib.parse import urlsplit

import jwt
from fastapi import Depends, HTTPException, Request, status
from sqlalchemy.orm import Session

from app.config import Settings, get_settings
from app.db import get_db
from app.models import User
from app.security import csrf_token_matches, decode_access_token

logger = logging.getLogger(__name__)

SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}

_UNAUTHORIZED = HTTPException(
    status_code=status.HTTP_401_UNAUTHORIZED,
    detail="Not authenticated",
    headers={"WWW-Authenticate": "Bearer"},
)


@dataclass(frozen=True)
class AuthContext:
    user: User
    via: Literal["cookie", "bearer"]
    claims: dict


def _bearer_token(request: Request) -> str | None:
    header = request.headers.get("authorization")
    if not header:
        return None
    scheme, _, token = header.partition(" ")
    if scheme.lower() != "bearer" or not token.strip():
        raise _UNAUTHORIZED
    return token.strip()


def get_auth_context(
    request: Request,
    db: Annotated[Session, Depends(get_db)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> AuthContext:
    # An explicit Authorization header takes precedence over the ambient cookie.
    token = _bearer_token(request)
    via: Literal["cookie", "bearer"] = "bearer"
    if token is None:
        token = request.cookies.get(settings.auth_cookie_name)
        via = "cookie"
    if not token:
        raise _UNAUTHORIZED

    try:
        claims = decode_access_token(settings, token)
        user_id = uuid.UUID(claims["sub"])
    except (jwt.InvalidTokenError, ValueError, TypeError):
        # Do not log the token itself.
        logger.info("Rejected invalid access token (via %s)", via)
        raise _UNAUTHORIZED from None

    user = db.get(User, user_id)  # identity comes only from the verified token
    if user is None or not user.is_active:
        raise _UNAUTHORIZED
    return AuthContext(user=user, via=via, claims=claims)


def get_current_user(ctx: Annotated[AuthContext, Depends(get_auth_context)]) -> User:
    return ctx.user


def _origin_of(url: str) -> str | None:
    parts = urlsplit(url)
    if not parts.scheme or not parts.netloc:
        return None
    return f"{parts.scheme}://{parts.netloc}".lower()


def verify_trusted_origin(
    request: Request, settings: Annotated[Settings, Depends(get_settings)]
) -> None:
    """Reject unsafe requests whose Origin (or, failing that, Referer) is not trusted.

    Browsers send Origin on every cross-site and same-origin POST/PUT/PATCH/DELETE made
    by fetch/forms, so a missing header means a non-browser client (curl, server-to-server),
    which cannot carry a victim's cookies via CSRF anyway.
    """
    if request.method in SAFE_METHODS:
        return
    trusted = {o.lower() for o in settings.trusted_origins}
    origin = request.headers.get("origin")
    if origin is not None:
        if origin == "null" or origin.lower().rstrip("/") not in trusted:
            raise HTTPException(status.HTTP_403_FORBIDDEN, detail="Untrusted origin")
        return
    referer = request.headers.get("referer")
    if referer is not None and _origin_of(referer) not in trusted:
        raise HTTPException(status.HTTP_403_FORBIDDEN, detail="Untrusted origin")


def require_csrf(
    request: Request,
    ctx: Annotated[AuthContext, Depends(get_auth_context)],
    settings: Annotated[Settings, Depends(get_settings)],
    _origin: Annotated[None, Depends(verify_trusted_origin)],
) -> AuthContext:
    """CSRF protection for cookie-authenticated state-changing requests.

    Signed double-submit: the CSRF token is sent in a readable cookie and must be echoed in
    the X-CSRF-Token header; its SHA-256 digest is bound into the signed JWT, so a token
    planted by an attacker (cookie tossing) does not validate. Bearer-authenticated requests
    are not ambient credentials and skip the token check.
    """
    if request.method in SAFE_METHODS or ctx.via == "bearer":
        return ctx
    header_token = request.headers.get(settings.csrf_header_name)
    if not header_token or not csrf_token_matches(header_token, ctx.claims["csrf"]):
        raise HTTPException(status.HTTP_403_FORBIDDEN, detail="CSRF token missing or invalid")
    return ctx


CurrentUser = Annotated[User, Depends(get_current_user)]
DbSession = Annotated[Session, Depends(get_db)]
