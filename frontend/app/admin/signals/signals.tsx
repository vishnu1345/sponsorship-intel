"use client";

import { useCallback, useState } from "react";

import { EmptyState, ErrorState, PageHeader, Pager, Skeleton } from "@/components/ui";
import { ApiError, apiFetch } from "@/lib/api";
import { useApp } from "@/lib/app-context";
import type { Paged } from "@/lib/admin";
import { reasonLabel, type EventDetail, type EventRow, type SignalsSummary } from "@/lib/admin-intel";
import { formatDate, pageCount } from "@/lib/leads";
import { useFetch } from "@/lib/use-fetch";

const SIZE = 20;

export default function SignalsAdmin() {
  const [page, setPage] = useState(1);
  const [status, setStatus] = useState("");
  const [q, setQ] = useState("");
  const [selected, setSelected] = useState<string | null>(null);
  const summary = useFetch<SignalsSummary>("/admin/signals");
  const qs = new URLSearchParams({ page: String(page), page_size: String(SIZE) });
  if (status) qs.set("status", status);
  if (q.trim()) qs.set("q", q.trim());
  const list = useFetch<Paged<EventRow>>(`/admin/signals/events?${qs}`);

  return (
    <>
      <PageHeader title="Signals & events" subtitle="Automatic classification and eligibility decisions. Corrections are optional and audited; the policy never overrides a manual decision."
        actions={<button type="button" className="secondary" onClick={() => { summary.reload(); list.reload(); }}>Refresh</button>} />
      {summary.error ? <ErrorState message={summary.error} onRetry={summary.reload} /> : !summary.data ? <Skeleton lines={3} label="Loading summary" /> : (
        <div className="metric-grid" data-testid="signals-summary">
          <Metric label="Classification queue" value={summary.data.classification_queue} />
          <Metric label="Evaluation queue" value={summary.data.evaluation_queue} />
          <Metric label="Classification errors" value={summary.data.classification_errors} />
          <Metric label="Identity conflicts" value={summary.data.identity_conflicts} />
          <section className="panel">
            <h2>Events</h2>
            <ul className="compact-list">{Object.entries(summary.data.events).map(([k, n]) => <li key={k}>{k.replace("/", " · ")}: <strong>{n}</strong></li>)}</ul>
            <p className="hint">Rules {summary.data.classification_version ?? "?"} · policy {String(summary.data.policy?.version ?? "?")}</p>
          </section>
          <section className="panel">
            <h2>Why events are pending</h2>
            {Object.keys(summary.data.pending_reasons).length === 0 ? <p className="hint">Nothing pending.</p> : (
              <ul className="compact-list">{Object.entries(summary.data.pending_reasons).map(([k, n]) => <li key={k}>{reasonLabel(k)}: <strong>{n}</strong></li>)}</ul>
            )}
          </section>
        </div>
      )}

      <div className="filters">
        <label>Status<select value={status} onChange={(e) => { setPage(1); setStatus(e.target.value); }}>
          <option value="">Any</option><option value="accepted">Accepted</option><option value="candidate">Pending</option><option value="rejected">Rejected</option>
        </select></label>
        <label className="grow">Search<input value={q} maxLength={100} placeholder="Brand or event" onChange={(e) => { setPage(1); setQ(e.target.value); }} /></label>
      </div>
      {list.error ? <ErrorState message={list.error} onRetry={list.reload} /> : !list.data ? <Skeleton lines={6} label="Loading events" /> : list.data.items.length === 0 ? (
        <EmptyState title="No events match">Change the filters.</EmptyState>
      ) : (
        <>
          <div className="table-wrap"><table className="table" data-testid="events-table">
            <thead><tr><th>Brand</th><th>Event</th><th>Status</th><th>Signal</th><th>Audience · relevance</th><th>Evidence</th><th>Reasons</th><th>Leads</th></tr></thead>
            <tbody>{list.data.items.map((e) => (
              <tr key={e.id}>
                <td>{e.brand}{e.brand_verification === "provisional" ? <span className="hint"> (provisional)</span> : null}</td>
                <td><button type="button" className="link-button" onClick={() => setSelected(e.id)}>{e.title}</button></td>
                <td>{e.status}{e.review_source === "manual" ? " (manual)" : ""}</td>
                <td>{e.signal_type ?? "–"}</td>
                <td>{e.audience ?? "–"} · {e.marketing_relevance ?? "–"}</td>
                <td>{e.articles} article(s){e.evidence_confidence ? `, ${e.evidence_confidence}` : ""}</td>
                <td>{(e.decision_reasons ?? []).slice(0, 2).map(reasonLabel).join("; ")}</td>
                <td>{e.leads}</td>
              </tr>))}
            </tbody>
          </table></div>
          <Pager page={page} pages={pageCount(list.data.total, SIZE)} onPage={setPage} label="Events" />
        </>
      )}
      {selected ? <EventPanel id={selected} onClose={() => setSelected(null)} onChanged={() => { list.reload(); summary.reload(); }} /> : null}
    </>
  );
}

function Metric({ label, value }: { label: string; value: number }) {
  return <section className="panel metric"><span className="metric-value">{value}</span><span className="metric-label">{label}</span></section>;
}

function EventPanel({ id, onClose, onChanged }: { id: string; onClose: () => void; onChanged: () => void }) {
  const { onUnauthorized } = useApp();
  const detail = useFetch<EventDetail>(`/admin/signals/events/${id}`);
  const [notes, setNotes] = useState("");
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<{ ok: boolean; text: string } | null>(null);
  const reload = detail.reload;

  const act = useCallback(async (action: "accept" | "reject" | "reconsider") => {
    setBusy(true); setMsg(null);
    try {
      await apiFetch(`/admin/signals/events/${id}/actions`, { method: "POST", body: JSON.stringify({ action, ...(notes.trim() ? { notes: notes.trim() } : {}) }) });
      setMsg({ ok: true, text: action === "reconsider" ? "Handed back to the automatic policy." : `Marked ${action}ed (manual, audited).` });
      reload(); onChanged();
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) { onUnauthorized(); return; }
      setMsg({ ok: false, text: err instanceof Error ? err.message : "Action failed." });
    } finally { setBusy(false); }
  }, [id, notes, onChanged, onUnauthorized, reload]);

  const d = detail.data;
  return (
    <section className="panel" aria-labelledby="event-detail-title" data-testid="event-detail">
      <div className="actions"><h2 id="event-detail-title">{d ? `${d.brand}: ${d.title}` : "Event"}</h2><button type="button" className="secondary" onClick={onClose}>Close</button></div>
      {detail.error ? <ErrorState message={detail.error} onRetry={reload} /> : !d ? <Skeleton lines={4} label="Loading event" /> : (
        <>
          <p>Status <strong>{d.status}</strong> ({d.review_source ?? "unreviewed"}) · signal {d.signal_type ?? "–"} · audience {d.audience ?? "–"} · relevance {d.marketing_relevance ?? "–"} · evidence {d.evidence_confidence ?? "–"}</p>
          <p className="hint">Reasons: {(d.decision_reasons ?? []).map(reasonLabel).join("; ") || "–"}{d.relevance_reasons?.length ? ` · cues: ${d.relevance_reasons.join(", ")}` : ""}</p>
          {d.observed_fact ? <blockquote>{d.observed_fact}</blockquote> : null}
          <h3>Evidence</h3>
          <ul className="compact-list">{d.evidence.map((ev) => (
            <li key={ev.article_id}>
              <a href={ev.url} target="_blank" rel="noopener noreferrer nofollow">{ev.title}</a> <span className="hint">{ev.source} · {formatDate(ev.published_at)}</span><br />
              <span className="hint">{ev.signal_type ?? "no signal"} · {ev.strength ?? "–"} · role {ev.brand_role ?? "–"} · {ev.method ?? "–"}{ev.quote_field ? ` · from ${ev.quote_field}` : ""}</span>
              {ev.quote ? <blockquote>{ev.quote}</blockquote> : null}
            </li>))}
          </ul>
          <h3>Decision history</h3>
          <ul className="compact-list">{d.decisions.map((x, i) => (
            <li key={i}>{formatDate(x.created_at, true)}: {x.previous_status ?? "new"} → <strong>{x.status}</strong> by {x.actor} <span className="hint">({(x.reasons ?? []).map(reasonLabel).join("; ")})</span></li>))}
          </ul>
          <p>Leads: {Object.entries(d.leads).map(([k, n]) => `${k} ${n}`).join(", ") || "none"}</p>
          <label>Note (optional, stored in the audit log)<input value={notes} maxLength={1000} onChange={(e) => setNotes(e.target.value)} /></label>
          <p className="actions">
            <button type="button" disabled={busy} onClick={() => act("accept")}>Accept</button>
            <button type="button" disabled={busy} className="secondary" onClick={() => act("reject")}>Reject</button>
            <button type="button" disabled={busy} className="secondary" onClick={() => act("reconsider")}>Return to automatic policy</button>
          </p>
          {msg ? <p role={msg.ok ? "status" : "alert"} className={msg.ok ? "success-note" : "form-error"}>{msg.text}</p> : null}
        </>
      )}
    </section>
  );
}
