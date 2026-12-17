"""Tenant isolation: one user can never read, change, delete or re-own another's notes."""

import uuid

from sqlalchemy import select

from app.db import get_sessionmaker
from app.models import Note

from .conftest import csrf_headers, register_and_login


def _create(client, content: str) -> dict:
    resp = client.post("/notes", json={"content": content}, headers=csrf_headers(client))
    assert resp.status_code == 201, resp.text
    return resp.json()


def _owner_of(note_id: str) -> uuid.UUID:
    with get_sessionmaker()() as db:
        return db.scalars(select(Note.user_id).where(Note.id == uuid.UUID(note_id))).one()


def test_crud_own_notes(client):
    user = register_and_login(client, "owner@example.com")
    note = _create(client, "  first  ")
    assert note["content"] == "first"
    assert "user_id" not in note
    assert _owner_of(note["id"]) == uuid.UUID(user["id"])

    assert client.get(f"/notes/{note['id']}").json()["content"] == "first"
    resp = client.patch(f"/notes/{note['id']}", json={"content": "edited"}, headers=csrf_headers(client))
    assert resp.status_code == 200 and resp.json()["content"] == "edited"
    assert [n["id"] for n in client.get("/notes").json()] == [note["id"]]
    assert client.delete(f"/notes/{note['id']}", headers=csrf_headers(client)).status_code == 204
    assert client.get(f"/notes/{note['id']}").status_code == 404


def test_notes_require_authentication(client):
    assert client.get("/notes").status_code == 401
    assert client.post("/notes", json={"content": "x"}).status_code == 401


def test_cross_tenant_read_update_delete_are_404(make_client):
    alice, bob = make_client(), make_client()
    alice_user = register_and_login(alice, "alice@example.com")
    register_and_login(bob, "bob@example.com")
    note = _create(alice, "alice private")
    url = f"/notes/{note['id']}"

    assert bob.get("/notes").json() == []
    assert bob.get(url).status_code == 404
    assert bob.patch(url, json={"content": "pwned"}, headers=csrf_headers(bob)).status_code == 404
    assert bob.delete(url, headers=csrf_headers(bob)).status_code == 404

    # Alice's note is untouched and still hers.
    assert alice.get(url).json()["content"] == "alice private"
    assert _owner_of(note["id"]) == uuid.UUID(alice_user["id"])


def test_cannot_set_or_change_ownership(make_client):
    alice, bob = make_client(), make_client()
    alice_user = register_and_login(alice, "alice2@example.com")
    bob_user = register_and_login(bob, "bob2@example.com")

    # Supplying user_id on create is rejected outright (no silent acceptance).
    resp = bob.post(
        "/notes", json={"content": "planted", "user_id": alice_user["id"]}, headers=csrf_headers(bob)
    )
    assert resp.status_code == 422
    assert alice.get("/notes").json() == []

    # Re-assigning ownership on update is rejected too.
    note = _create(bob, "bob's")
    resp = bob.patch(
        f"/notes/{note['id']}",
        json={"content": "gift", "user_id": alice_user["id"]},
        headers=csrf_headers(bob),
    )
    assert resp.status_code == 422
    assert _owner_of(note["id"]) == uuid.UUID(bob_user["id"])
    assert alice.get(f"/notes/{note['id']}").status_code == 404


def test_notes_are_listed_per_tenant(make_client):
    a, b = make_client(), make_client()
    register_and_login(a, "a@example.com")
    register_and_login(b, "b@example.com")
    _create(a, "a1")
    _create(a, "a2")
    _create(b, "b1")
    assert sorted(n["content"] for n in a.get("/notes").json()) == ["a1", "a2"]
    assert [n["content"] for n in b.get("/notes").json()] == ["b1"]


def test_deleting_user_cascades_to_their_notes(client):
    user = register_and_login(client, "gone@example.com")
    note = _create(client, "bye")
    from app.models import User

    with get_sessionmaker()() as db:
        db.delete(db.get(User, uuid.UUID(user["id"])))
        db.commit()
        assert db.get(Note, uuid.UUID(note["id"])) is None
