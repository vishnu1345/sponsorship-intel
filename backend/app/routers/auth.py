"""Signup, login and logout."""

import logging
from typing import Annotated

import jwt
from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.config import Settings, get_settings
from app.deps import DbSession, verify_trusted_origin
from app.models import User
from app.profiles import user_out
from app.rate_limit import auth_rate_limit, enforce_rate_limit
from app.schemas import LoginRequest, SignupRequest, UserOut
from app.security import (
    create_access_token,
    csrf_token_matches,
    decode_access_token,
    hash_password,
    new_csrf_token,
    verify_password,
)

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/auth", tags=["auth"])

SettingsDep = Annotated[Settings, Depends(get_settings)]

_INVALID_CREDENTIALS = HTTPException(
    status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid email or password"
)


def _set_auth_cookies(response: Response, settings: Settings, token: str, csrf: str) -> None:
    max_age = settings.jwt_expire_minutes * 60
    common = {
        "max_age": max_age,
        "path": "/",
        "secure": settings.auth_cookie_secure,
        "samesite": "lax",
    }
    response.set_cookie(settings.auth_cookie_name, token, httponly=True, **common)
    # Readable by same-origin JS so it can be echoed in the X-CSRF-Token header.
    response.set_cookie(settings.csrf_cookie_name, csrf, httponly=False, **common)


def _clear_auth_cookies(response: Response, settings: Settings) -> None:
    for name, httponly in ((settings.auth_cookie_name, True), (settings.csrf_cookie_name, False)):
        response.delete_cookie(
            name, path="/", secure=settings.auth_cookie_secure, httponly=httponly, samesite="lax"
        )


@router.post(
    "/signup",
    status_code=status.HTTP_201_CREATED,
    response_model=UserOut,
    dependencies=[Depends(auth_rate_limit), Depends(verify_trusted_origin)],
)
def signup(body: SignupRequest, db: DbSession, settings: SettingsDep) -> UserOut:
    pilot = settings.pilot_allowed_emails
    if pilot and body.email.lower() not in pilot:  # private pilot: invited addresses only
        raise HTTPException(status.HTTP_403_FORBIDDEN, detail="Registration is limited to invited pilot accounts")
    user = User(email=body.email, hashed_password=hash_password(body.password), is_pilot=bool(pilot))
    db.add(user)
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        constraint = getattr(getattr(exc.orig, "diag", None), "constraint_name", None)
        if constraint == "uq_users_email":
            raise HTTPException(status.HTTP_409_CONFLICT, detail="Email already registered") from None
        raise
    logger.info("User registered id=%s", user.id)
    return UserOut(id=user.id, email=user.email, onboarding_completed=False)


@router.post(
    "/login",
    response_model=UserOut,
    dependencies=[Depends(auth_rate_limit), Depends(verify_trusted_origin)],
)
def login(body: LoginRequest, response: Response, db: DbSession, settings: SettingsDep) -> UserOut:
    # Per-account limit as well: cannot be bypassed by changing client address/headers.
    enforce_rate_limit(f"login-account|{body.email}")
    user = db.scalars(select(User).where(User.email == body.email)).one_or_none()
    valid, updated_hash = verify_password(body.password, user.hashed_password if user else None)
    if user is None or not valid or not user.is_active:
        raise _INVALID_CREDENTIALS
    if settings.pilot_allowed_emails and user.email.lower() not in settings.pilot_allowed_emails:
        raise _INVALID_CREDENTIALS  # private pilot: same answer as a wrong password (no account probing)
    if updated_hash:
        user.hashed_password = updated_hash
        db.commit()

    csrf = new_csrf_token()
    token = create_access_token(settings, user.id, csrf)
    _set_auth_cookies(response, settings, token, csrf)
    response.headers["Cache-Control"] = "no-store"
    # onboarding_completed lets the client route to /onboarding or /dashboard right away.
    return user_out(db, user)


@router.post(
    "/logout",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(verify_trusted_origin)],
)
def logout(request: Request, settings: SettingsDep) -> Response:
    """Clears the auth cookies. This does NOT revoke the JWT: a copy of the token stays
    valid until it expires (server-side revocation is a documented future improvement)."""
    token = request.cookies.get(settings.auth_cookie_name)
    if token:
        try:
            claims = decode_access_token(settings, token)
        except jwt.InvalidTokenError:
            claims = None  # stale/invalid session: nothing to protect, just clear it
        if claims is not None:
            header = request.headers.get(settings.csrf_header_name)
            if not header or not csrf_token_matches(header, claims["csrf"]):
                raise HTTPException(status.HTTP_403_FORBIDDEN, detail="CSRF token missing or invalid")
    response = Response(status_code=status.HTTP_204_NO_CONTENT)
    _clear_auth_cookies(response, settings)
    return response
