"use client";

import { useRouter } from "next/navigation";
import { useCallback, useEffect, useState, type FormEvent } from "react";

import Link from "next/link";

import InstagramConnectPlaceholder from "@/components/instagram-connect-placeholder";
import { ApiError, apiFetch, type Category, type Note, type Profile } from "@/lib/api";
import NotificationBell from "@/components/notification-bell";
import { useSession } from "@/lib/use-session";

import Opportunities from "./opportunities";

export default function Dashboard() {
  const router = useRouter();
  const { state } = useSession("onboarded");
  const user = state.status === "ready" ? state.user : null;
  const [profile, setProfile] = useState<Profile | null>(null);
  const [labels, setLabels] = useState<Record<string, string>>({});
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
    if (!user) return; // wait until the session gate has resolved
    let cancelled = false;
    Promise.all([
      apiFetch<Profile>("/users/profile"),
      apiFetch<Category[]>("/taxonomy/categories"),
      apiFetch<Note[]>("/notes"),
    ])
      .then(([p, cats, list]) => {
        if (cancelled) return;
        setProfile(p);
        setLabels(Object.fromEntries(cats.map((c) => [c.id, c.label])));
        setNotes(list);
      })
      .catch((err) => !cancelled && handleError(err));
    return () => {
      cancelled = true;
    };
  }, [user, handleError]);

  const onUnauthorized = useCallback(() => router.replace("/login"), [router]);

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

  if (state.status === "error") return <p role="alert" className="form-error">{state.message}</p>;
  if (!user || !profile) {
    return error ? <p role="alert" className="form-error">{error}</p> : <p>Loading your account…</p>;
  }

  return (
    <>
      <header className="dash-header">
        <p>
          Signed in as <strong data-testid="user-email">{user.email}</strong>
        </p>
        <div className="dash-actions">
          <Link href="/dashboard/digests">Digests</Link>
          <Link href="/dashboard/notifications">Notification settings</Link>
          <NotificationBell onUnauthorized={onUnauthorized} />
          <button type="button" onClick={logout} disabled={busy}>Log out</button>
        </div>
      </header>

      {error && <p role="alert" className="form-error">{error}</p>}

      <Opportunities onUnauthorized={onUnauthorized} />

      <section className="profile-card" aria-labelledby="profile-heading">
        <h2 id="profile-heading" data-testid="profile-display-name">{profile.display_name}</h2>
        <dl>
          <dt>Categories</dt>
          <dd data-testid="profile-categories">{profile.categories.map((c) => labels[c] ?? c).join(", ")}</dd>
          <dt>Instagram</dt>
          <dd>
            <span data-testid="profile-ig-handle">@{profile.ig_handle}</span>{" "}
            <span className="badge" title="Entered by you; not verified with Instagram">Self-reported · unverified</span>
          </dd>
          <dt>Followers</dt>
          <dd>
            <span data-testid="profile-audience-size">{profile.audience_size.toLocaleString("en-US")}</span>{" "}
            <span className="badge" title="Entered by you; not verified with Instagram">Self-reported · unverified</span>
          </dd>
          <dt>Onboarding completed</dt>
          <dd>{profile.onboarding_completed_at ? new Date(profile.onboarding_completed_at).toLocaleString() : "Not yet"}</dd>
          <dt>Terms accepted</dt>
          <dd>
            {profile.terms_accepted_at ? new Date(profile.terms_accepted_at).toLocaleDateString() : "—"}{" "}
            <span className="hint">(version {profile.terms_version})</span>
          </dd>
        </dl>
        <p className="hint">
          Verified data from Instagram will appear separately once account connection is available.
        </p>
        <InstagramConnectPlaceholder />
      </section>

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
