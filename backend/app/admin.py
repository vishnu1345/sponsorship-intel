"""TEMPORARY internal administration guard: a shared API key in the X-Admin-API-Key header.

Development-phase mechanism only. Before a public production launch it must be replaced by
real administrative authentication (individual admin identities, roles/permissions, MFA,
key rotation) and an audit log of every administrative change.
"""

import logging
import secrets
from dataclasses import dataclass
from typing import Annotated

from fastapi import Depends, HTTPException, Request, status
from sqlalchemy.orm import Session

from app.config import Settings, get_settings
from app.db import get_db
from app.deps import get_auth_context
from app.models import User

logger = logging.getLogger(__name__)

ADMIN_KEY_HEADER = "X-Admin-API-Key"


def require_admin(request: Request, settings: Annotated[Settings, Depends(get_settings)]) -> None:
    configured = settings.admin_api_key
    if configured is None:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, detail="Administrative API is not configured")
    provided = request.headers.get(ADMIN_KEY_HEADER)
    if not provided:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, detail="Admin API key required")
    # Constant-time comparison on bytes (compare_digest rejects non-ASCII str).
    if not secrets.compare_digest(provided.encode("utf-8"), configured.get_secret_value().encode("utf-8")):
        logger.warning("Rejected invalid admin API key on %s %s", request.method, request.url.path)  # key never logged
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, detail="Invalid admin API key")


@dataclass(frozen=True)
class RegistryViewer:
    """Who is reading creator-facing registry data: an authenticated creator or an admin."""

    is_admin: bool
    user: User | None


def get_registry_viewer(
    request: Request,
    db: Annotated[Session, Depends(get_db)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> RegistryViewer:
    """If an admin key header is present it must be valid (admin view); otherwise the normal
    user authentication (cookie or Bearer) applies."""
    if ADMIN_KEY_HEADER.lower() in request.headers:
        require_admin(request, settings)
        return RegistryViewer(is_admin=True, user=None)
    ctx = get_auth_context(request, db, settings)
    return RegistryViewer(is_admin=False, user=ctx.user)


AdminOnly = Depends(require_admin)
Viewer = Annotated[RegistryViewer, Depends(get_registry_viewer)]
