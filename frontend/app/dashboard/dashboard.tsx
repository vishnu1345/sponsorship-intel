"use client";

import { useRouter } from "next/navigation";
import { useCallback, useEffect, useState, type FormEvent } from "react";

import { ApiError, apiFetch, type Note, type User } from "@/lib/api";

export default function Dashboard() {
  const router = useRouter();
  const [user, setUser] = useState<User | null>(null);
  const [notes, setNotes] = useState<Note[]>([]);
  const [draft, setDraft] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const handleError = useCallback(
    (err: unknown) => {
      if (err instanceof ApiError && err.status === 401) {
        router.replace("/login");
        return;
      }
      setError(err instanceof Error ? err.message : "Something went wrong.");
    },
    [router],
  );

  useEffect(() => {
    let cancelled = false;
    Promise.all([apiFetch<User>("/users/me"), apiFetch<Note[]>("/notes")])
      .then(([me, list]) => {
        if (cancelled) return;
        setUser(me);
        setNotes(list);
      })
      .catch((err) => !cancelled && handleError(err));
    return () => {
      cancelled = true;
    };
  }, [handleError]);

  async function addNote(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!draft.trim()) return;
    setBusy(true);
    setError(null);
    try {
      const note = await apiFetch<Note>("/notes", { method: "POST", body: JSON.stringify({ content: draft }) });
      setNotes((prev) => [note, ...prev]);
      setDraft("");
    } catch (err) {
      handleError(err);
    } finally {
      setBusy(false);
    }
  }

  async function deleteNote(id: string) {
    setError(null);
    try {
      await apiFetch(`/notes/${id}`, { method: "DELETE" });
      setNotes((prev) => prev.filter((n) => n.id !== id));
    } catch (err) {
      handleError(err);
    }
  }

  async function logout() {
    setBusy(true);
    try {
      await apiFetch("/auth/logout", { method: "POST" });
    } catch {
      // Even if the request fails, leave the dashboard.
    }
    router.replace("/login");
  }

  if (!user) {
    return error ? <p role="alert" className="form-error">{error}</p> : <p>Loading your account…</p>;
  }

  return (
    <>
      <header className="dash-header">
        <p>
          Signed in as <strong data-testid="user-email">{user.email}</strong>
        </p>
        <button type="button" onClick={logout} disabled={busy}>Log out</button>
      </header>

      {error && <p role="alert" className="form-error">{error}</p>}

      <section>
        <h2>Private notes</h2>
        <p className="hint">Temporary demo of tenant isolation: only you can see these.</p>
        <form className="note-form" onSubmit={addNote}>
          <input value={draft} onChange={(e) => setDraft(e.target.value)} placeholder="Write a note"
            maxLength={10000} disabled={busy} aria-label="New note" />
          <button type="submit" disabled={busy || !draft.trim()}>{busy ? "Saving…" : "Add"}</button>
        </form>
        {notes.length === 0 ? (
          <p className="hint">No notes yet.</p>
        ) : (
          <ul className="notes">
            {notes.map((n) => (
              <li key={n.id}>
                <span>{n.content}</span>
                <button type="button" onClick={() => deleteNote(n.id)} aria-label="Delete note">Delete</button>
              </li>
            ))}
          </ul>
        )}
      </section>
    </>
  );
}
