"""Administrator authorization for the web console (Phase 14), on top of the normal session authentication.

An administrator is an ordinary authenticated user whose `users.is_admin` is true IN THE DATABASE (re-read on every
request; it is not a token claim, so revoking takes effect at once). The flag is set only by the trusted backend command
`python -m app.admin_cli`; no API can grant it, and no request body can carry it. Every /admin route depends on
`AdminUser` (reads) or `AdminWrite` (writes: admin + trusted Origin + CSRF token), independently of any frontend guard.
The legacy X-Admin-API-Key mechanism (app.admin) is untouched and is never reachable from the browser/web proxy."""

from __future__ import annotations

import logging
from typing import Annotated

from fastapi import Depends, HTTPException, status

from app.deps import AuthContext, get_auth_context, require_csrf
from app.models import User

logger = logging.getLogger(__name__)


def require_admin_user(ctx: Annotated[AuthContext, Depends(get_auth_context)]) -> User:
    if not ctx.user.is_admin:
        logger.info("admin.denied user_id=%s", ctx.user.id)  # no email in logs
        raise HTTPException(status.HTTP_403_FORBIDDEN, detail="Administrator access required")
    return ctx.user


def require_admin_write(ctx: Annotated[AuthContext, Depends(require_csrf)]) -> User:
    if not ctx.user.is_admin:
        logger.info("admin.denied user_id=%s", ctx.user.id)
        raise HTTPException(status.HTTP_403_FORBIDDEN, detail="Administrator access required")
    return ctx.user


AdminUser = Annotated[User, Depends(require_admin_user)]
AdminWrite = Annotated[User, Depends(require_admin_write)]
