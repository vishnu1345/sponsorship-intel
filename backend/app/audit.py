"""Audit trail for sensitive administrative actions (Phase 14). Records WHO did WHAT to WHICH object, with changed field
names and ids only: never passwords, tokens, API keys or free-text values. Written in the change's transaction where the
service allows it; the brand/source handlers reused from the Phase 4 API commit internally, so their audit row is committed
immediately after (a crash in between could lose that one record; the change itself is never lost)."""

from __future__ import annotations

import re

from sqlalchemy.orm import Session

from app.models import AdminAuditLog, User

_SAFE = re.compile(r"^[a-z0-9_.:-]{1,60}$")


def record(db: Session, actor: User | None, action: str, target_type: str, target_id: object | None = None,
           details: dict | None = None) -> None:
    clean = {k: v for k, v in (details or {}).items() if _SAFE.match(str(k)) and isinstance(v, (str, int, float, bool, list, type(None)))}
    for k, v in list(clean.items()):  # lists of short scalars only (e.g. changed field names)
        if isinstance(v, list):
            clean[k] = [x for x in v if isinstance(x, (str, int, bool)) and len(str(x)) <= 100][:50]
        elif isinstance(v, str):
            clean[k] = v[:100]
    db.add(AdminAuditLog(actor_user_id=actor.id if actor else None, actor_label=actor.email if actor else "cli",
                         action=action, target_type=target_type, target_id=str(target_id) if target_id else None,
                         details=clean))
