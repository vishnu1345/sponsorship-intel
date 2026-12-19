"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useEffect, useState } from "react";

import { ApiError, apiFetch } from "@/lib/api";
import { deliveryLabel, whenText, type DigestSummary, type Page } from "@/lib/notifications";
import { useSession } from "@/lib/use-session";

export default function DigestList() {
  const router = useRouter();
  const { state } = useSession("onboarded");
  const ready = state.status === "ready";
  const [page, setPage] = useState(1);
  const [data, setData] = useState<Page<DigestSummary> | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (!ready) return;
    let cancelled = false;
    apiFetch<Page<DigestSummary>>(`/digests?page=${page}&page_size=10`)
      .then((d) => !cancelled && setData(d))
      .catch((err) => {
        if (cancelled) return;
        if (err instanceof ApiError && err.status === 401) router.replace("/login");
        else setError(err instanceof Error ? err.message : "Could not load digests.");
      });
    return () => { cancelled = true; };
  }, [ready, page, router]);

  if (state.status === "error") return <p role="alert" className="form-error">{state.message}</p>;
  if (error) return <p role="alert" className="form-error">{error}</p>;
  if (!data) return <p>Loading digests…</p>;
  const pages = Math.max(1, Math.ceil(data.total / data.page_size));
  return (
    <>
      <p><Link href="/dashboard">← Dashboard</Link> · <Link href="/dashboard/notifications">Notification settings</Link></p>
      {data.items.length === 0 ? (
        <p className="hint" data-testid="no-digests">No digests yet. A digest is created only when there are new opportunities worth telling you about.</p>
      ) : (
        <ul className="digest-list">
          {data.items.map((d) => (
            <li key={d.id} className="profile-card" data-testid="digest-row">
              <h2><Link href={`/dashboard/digests/${d.id}`}>{d.item_count === 0 ? "Status update: no new opportunities" : `${d.item_count} ${d.item_count === 1 ? "opportunity" : "opportunities"}`} · {whenText(d.scheduled_for, d.timezone)}</Link></h2>
              <p className="hint">
                {d.frequency === "weekly" ? "Weekly" : "Daily"} digest{d.trigger === "manual" ? " (manual run)" : ""} ·
                In app: {deliveryLabel(d.channels.in_app?.status)} · Email: {deliveryLabel(d.channels.email?.status)}
              </p>
            </li>
          ))}
        </ul>
      )}
      {pages > 1 && (
        <p>
          <button type="button" disabled={page <= 1} onClick={() => setPage(page - 1)}>Previous</button>{" "}
          Page {page} of {pages}{" "}
          <button type="button" disabled={page >= pages} onClick={() => setPage(page + 1)}>Next</button>
        </p>
      )}
    </>
  );
}
