"use client";

import Link from "next/link";
import { useParams, useRouter } from "next/navigation";
import { useEffect, useState } from "react";

import { ApiError, apiFetch } from "@/lib/api";
import { formatScore, signalLabel } from "@/lib/leads";
import { DELIVERY_LABELS, UUID_RE, deliveryLabel, whenText, type ChannelStatus, type DigestDetail } from "@/lib/notifications";
import { useSession } from "@/lib/use-session";

function Channel({ name, c }: { name: string; c?: ChannelStatus }) {
  const info = c ? DELIVERY_LABELS[c.status] : undefined;
  return (
    <li>
      <strong>{name}:</strong> {deliveryLabel(c?.status)}
      {info && <span className="hint"> — {info.detail}</span>}
      {c && !c.counted_as_notification && c.status !== "pending" && c.status !== "cancelled" && (
        <span className="hint"> Not counted as a notification.</span>
      )}
    </li>
  );
}

export default function DigestDetailView() {
  const router = useRouter();
  const id = useParams<{ digestId: string }>()?.digestId ?? "";
  const { state } = useSession("onboarded");
  const ready = state.status === "ready";
  const [d, setD] = useState<DigestDetail | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [notFound, setNotFound] = useState(false);
  const validId = UUID_RE.test(id);

  useEffect(() => {
    if (!ready || !validId) return;
    let cancelled = false;
    apiFetch<DigestDetail>(`/digests/${id}`)
      .then((x) => !cancelled && setD(x))
      .catch((err) => {
        if (cancelled) return;
        if (err instanceof ApiError && err.status === 401) router.replace("/login");
        else if (err instanceof ApiError && err.status === 404) setNotFound(true);
        else setError(err instanceof Error ? err.message : "Could not load the digest.");
      });
    return () => { cancelled = true; };
  }, [ready, id, validId, router]);

  if (state.status === "error") return <p role="alert" className="form-error">{state.message}</p>;
  if (!validId || notFound) return <><p role="alert">Digest not found.</p><p><Link href="/dashboard/digests">← Digests</Link></p></>;
  if (error) return <p role="alert" className="form-error">{error}</p>;
  if (!d) return <p>Loading digest…</p>;
  return (
    <>
      <p><Link href="/dashboard/digests">← Digest history</Link></p>
      <h1>Digest · {whenText(d.scheduled_for, d.timezone)}</h1>
      <p className="hint">{d.frequency === "weekly" ? "Weekly" : "Daily"} digest · {d.item_count} {d.item_count === 1 ? "opportunity" : "opportunities"} · {d.timezone}</p>
      <ul className="channels" data-testid="digest-channels">
        <Channel name="In app" c={d.channels.in_app} />
        <Channel name="Email" c={d.channels.email} />
      </ul>
      {d.item_count === 0 && (
        <p data-testid="digest-status-only">No new opportunities matched your profile for this digest. This was a status update only.</p>
      )}
      <ol className="opp-list">
        {d.items.map((i) => (
          <li key={i.position} className={`opp-card ${i.snapshot.sponsorship_confirmed ? "kind-explicit_collaboration" : "kind-potential"}`} data-testid="digest-item">
            <p className="opp-brand">{i.snapshot.brand_name}</p>
            <h3>{i.snapshot.event_title}</h3>
            <p>{i.snapshot.reason ?? "Matches your profile."}</p>
            <p>
              <span className="badge">{i.snapshot.sponsorship_confirmed ? "Sponsorship interest confirmed by a reviewer" : "Not confirmed: a brand signal, not a sponsorship offer"}</span>{" "}
              <span className="badge">{signalLabel(i.snapshot.signal_type)}</span>{" "}
              <span className="badge" title="Ranking score, not a probability">Score {formatScore(i.score)}</span>
            </p>
            {i.lead_id ? <p><Link href={`/dashboard/opportunities/${i.lead_id}`}>View opportunity</Link></p>
              : <p className="hint">This opportunity is no longer available.</p>}
          </li>
        ))}
      </ol>
      <p className="hint">{d.note}</p>
    </>
  );
}
