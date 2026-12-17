"""Temporary tenant-owned resource demonstrating application-level isolation.

Every query is scoped with `Note.user_id == <authenticated user id>`; another tenant's
note is indistinguishable from a missing one (404). Ownership is set server-side only.
"""

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Response, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.deps import AuthContext, CurrentUser, DbSession, require_csrf
from app.models import Note
from app.schemas import NoteCreate, NoteOut, NoteUpdate

router = APIRouter(prefix="/notes", tags=["notes"])

CsrfAuth = Annotated[AuthContext, Depends(require_csrf)]


def _get_owned_note(db: Session, note_id: uuid.UUID, owner_id: uuid.UUID) -> Note:
    note = db.scalars(
        select(Note).where(Note.id == note_id, Note.user_id == owner_id)
    ).one_or_none()
    if note is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Note not found")
    return note


@router.get("", response_model=list[NoteOut])
def list_notes(user: CurrentUser, db: DbSession) -> list[Note]:
    return list(
        db.scalars(
            select(Note).where(Note.user_id == user.id).order_by(Note.created_at.desc())
        )
    )


@router.post("", response_model=NoteOut, status_code=status.HTTP_201_CREATED)
def create_note(body: NoteCreate, ctx: CsrfAuth, db: DbSession) -> Note:
    note = Note(user_id=ctx.user.id, content=body.content)  # owner from the token only
    db.add(note)
    db.commit()
    db.refresh(note)
    return note


@router.get("/{note_id}", response_model=NoteOut)
def get_note(note_id: uuid.UUID, user: CurrentUser, db: DbSession) -> Note:
    return _get_owned_note(db, note_id, user.id)


@router.patch("/{note_id}", response_model=NoteOut)
def update_note(note_id: uuid.UUID, body: NoteUpdate, ctx: CsrfAuth, db: DbSession) -> Note:
    note = _get_owned_note(db, note_id, ctx.user.id)
    note.content = body.content
    db.commit()
    db.refresh(note)
    return note


@router.delete("/{note_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_note(note_id: uuid.UUID, ctx: CsrfAuth, db: DbSession) -> Response:
    note = _get_owned_note(db, note_id, ctx.user.id)
    db.delete(note)
    db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)
