"use client";

import Link from "next/link";
import { useCallback, useEffect, useRef, useState } from "react";

import { ApiError, apiFetch } from "@/lib/api";
import { badgeCount, unreadLabel, whenText, type AppNotification, type Page } from "@/lib/notifications";

const POLL_MS = 60_000;

export default function NotificationBell({ onUnauthorized }: { onUnauthorized: () => void }) {
  const [unread, setUnread] = useState(0);
  const [open, setOpen] = useState(false);
  const [items, setItems] = useState<AppNotification[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const box = useRef<HTMLDivElement>(null);

  const fail = useCallback((err: unknown) => {
    if (err instanceof ApiError && err.status === 401) onUnauthorized();
    else setError(err instanceof Error ? err.message : "Could not load notifications.");
  }, [onUnauthorized]);

  const refreshCount = useCallback(() => {
    apiFetch<{ unread: number }>("/notifications/unread-count").then((r) => setUnread(r.unread)).catch(fail);
  }, [fail]);

  useEffect(() => {
    refreshCount();
    const t = setInterval(refreshCount, POLL_MS);
    const onFocus = () => refreshCount();
    window.addEventListener("focus", onFocus);
    return () => {
      clearInterval(t);
      window.removeEventListener("focus", onFocus);
    };
  }, [refreshCount]);

  useEffect(() => {
    if (!open) return;
    const onDown = (e: MouseEvent) => !box.current?.contains(e.target as Node) && setOpen(false);
    const onKey = (e: KeyboardEvent) => e.key === "Escape" && setOpen(false);
    document.addEventListener("mousedown", onDown);
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("mousedown", onDown);
      document.removeEventListener("keydown", onKey);
    };
  }, [open]);

  function toggle() {
    const next = !open;
    setOpen(next);
    if (next) {
      setError(null);
      apiFetch<Page<AppNotification>>("/notifications?page_size=8").then((p) => setItems(p.items)).catch(fail);
      refreshCount();
    }
  }

  async function markRead(n: AppNotification) {
    if (n.read_at) return;
    try {
      await apiFetch(`/notifications/${n.id}/read`, { method: "POST" });
      setItems((prev) => prev?.map((x) => (x.id === n.id ? { ...x, read_at: new Date().toISOString() } : x)) ?? prev);
      setUnread((u) => Math.max(0, u - 1));
    } catch (err) {
      fail(err);
    }
  }

  async function readAll() {
    try {
      await apiFetch("/notifications/read-all", { method: "POST" });
      setItems((prev) => prev?.map((x) => ({ ...x, read_at: x.read_at ?? new Date().toISOString() })) ?? prev);
      setUnread(0);
    } catch (err) {
      fail(err);
    }
  }

  const count = badgeCount(unread);
  return (
    <div className="bell" ref={box}>
      <button type="button" className="bell-button" aria-label={unreadLabel(unread)} aria-expanded={open}
        aria-haspopup="true" onClick={toggle} data-testid="notification-bell">
        <span aria-hidden="true">🔔</span>
        {count && <span className="bell-count" data-testid="notification-unread">{count}</span>}
      </button>
      {open && (
        <div className="bell-panel" role="region" aria-label="Notifications">
          <div className="bell-head">
            <strong>Notifications</strong>
            <button type="button" onClick={readAll} disabled={unread === 0}>Mark all read</button>
          </div>
          {error && <p role="alert" className="form-error">{error}</p>}
          {items === null && !error && <p className="hint">Loading…</p>}
          {items?.length === 0 && <p className="hint">No notifications yet. Digests appear here when new opportunities match you.</p>}
          <ul>
            {items?.map((n) => (
              <li key={n.id} className={n.read_at ? "" : "unread"}>
                <Link href={`/dashboard/digests/${n.digest_id}`} onClick={() => { void markRead(n); setOpen(false); }}>
                  <span className="bell-title">{n.title}</span>
                  <span className="bell-body">{n.body.split("\n").slice(0, 3).join(" · ")}</span>
                  <span className="hint">{whenText(n.created_at)}{n.read_at ? "" : " · new"}</span>
                </Link>
              </li>
            ))}
          </ul>
          <p className="bell-foot">
            <Link href="/dashboard/digests" onClick={() => setOpen(false)}>All digests</Link>{" · "}
            <Link href="/dashboard/notifications" onClick={() => setOpen(false)}>Notification settings</Link>
          </p>
        </div>
      )}
    </div>
  );
}
