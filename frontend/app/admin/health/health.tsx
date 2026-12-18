"use client";

import { useState } from "react";

import { EmptyState, ErrorState, PageHeader, Skeleton } from "@/components/ui";
import { ApiError, apiFetch } from "@/lib/api";
import { useApp } from "@/lib/app-context";
import { fullTextShare, healthState, providerComponent, providerLabel, type Duplicate, type PipelineHealth, type SourceHealth } from "@/lib/admin-intel";
import { formatDate } from "@/lib/leads";
import { useFetch } from "@/lib/use-fetch";

export default function HealthAdmin() {
  const sources = useFetch<{ items: SourceHealth[] }>("/admin/source-health");
  const pipeline = useFetch<PipelineHealth>("/admin/pipeline-health");
  const dups = useFetch<{ items: Duplicate[]; merges: { id: string; source_name: string; target_name: string; method: string; actor: string; created_at: string }[] }>("/admin/identity/duplicates");
  return (
    <>
      <PageHeader title="Source health & identity" subtitle="Crawl state, rate limits and full-text coverage per source; suspected duplicate brands. Research-found publishers stay inactive until you activate them in Sources."
        actions={<button type="button" className="secondary" onClick={() => { sources.reload(); dups.reload(); pipeline.reload(); }}>Refresh</button>} />
      {sources.error ? <ErrorState message={sources.error} onRetry={sources.reload} /> : !sources.data ? <Skeleton lines={6} label="Loading sources" /> : (
        <div className="table-wrap"><table className="table" data-testid="source-health-table">
          <thead><tr><th>Source</th><th>Type</th><th>State</th><th>Last success</th><th>Articles (7 d)</th><th>Full text</th><th>Last error / proposal</th></tr></thead>
          <tbody>{sources.data.items.map((s) => {
            const state = healthState(s);
            return (
              <tr key={s.id}>
                <td>{s.name} <span className="hint">({s.origin})</span></td>
                <td>{s.source_type}</td>
                <td><span className="health-badge" data-state={state}>{state.replace("_", " ")}</span></td>
                <td>{formatDate(s.last_successful_at, true)}</td>
                <td>{s.articles} ({s.articles_7d})</td>
                <td>{s.fetch_full_text ? `${fullTextShare(s)} (${s.full_text_unavailable} unavailable)` : "off"}</td>
                <td className="hint url-cell">{s.proposed_ingestion ? `Proposed ${s.proposed_ingestion.source_type}: ${s.proposed_ingestion.url}` : s.last_error ? `${s.last_http_status ? `HTTP ${s.last_http_status}: ` : ""}${s.last_error}` : "–"}</td>
              </tr>);
          })}</tbody>
        </table></div>
      )}
      <PipelineSection p={pipeline} />
      <h2>Suspected duplicate brands</h2>
      {dups.error ? <ErrorState message={dups.error} onRetry={dups.reload} /> : !dups.data ? <Skeleton lines={3} label="Loading duplicates" /> : dups.data.items.length === 0 ? (
        <EmptyState title="No suspected duplicates">Pairs appear here when brands share a domain, an alias or a name prefix in the same articles.</EmptyState>
      ) : (
        <ul className="compact-list" data-testid="duplicates">{dups.data.items.map((d) => <DuplicateRow key={`${d.brand_a}-${d.brand_b}`} d={d} onMerged={dups.reload} />)}</ul>
      )}
      {dups.data?.merges.length ? (<><h2>Merge history</h2><ul className="compact-list">{dups.data.merges.map((m) => (
        <li key={m.id}>{formatDate(m.created_at, true)}: {m.source_name} → {m.target_name} <span className="hint">({m.method}, {m.actor})</span></li>))}</ul></>) : null}
    </>
  );
}

function PipelineSection({ p }: { p: ReturnType<typeof useFetch<PipelineHealth>> }) {
  if (p.error) return <ErrorState message={p.error} onRetry={p.reload} />;
  if (!p.data) return <Skeleton lines={3} label="Loading pipeline health" />;
  const m = p.data.matching_requests;
  const groups = Object.entries(p.data.research_groups);
  return (
    <section data-testid="pipeline-health">
      <h2>Providers</h2>
      {p.data.providers.length === 0 ? <p className="hint">No worker has reported provider state yet.</p> : (
        <div className="table-wrap"><table className="table">
          <thead><tr><th>Provider</th><th>Worker</th><th>State</th><th>Failures</th><th>Skipped calls</th><th>Last error</th><th>Reported</th></tr></thead>
          <tbody>{p.data.providers.map((x) => (
            <tr key={x.key}>
              <td>{x.provider}</td><td>{providerComponent(x.key)}</td>
              <td><span className="health-badge" data-state={x.state === "closed" ? "ok" : x.state === "disabled" ? "inactive" : "failing"}>{providerLabel(x)}</span></td>
              <td>{x.consecutive_failures}</td><td>{x.skipped_calls}</td>
              <td className="hint">{x.last_error ?? x.probe?.error ?? "–"}</td><td>{formatDate(x.updated_at, true)}</td>
            </tr>))}</tbody>
        </table></div>
      )}
      <h2>Creator matching requests</h2>
      <p>Pending {m.pending} · running {m.running} · done (24 h) {m.done_24h} · failed (24 h) {m.failed_24h} · request→match latency p50 {m.p50_s ?? "–"} s, p90 {m.p90_s ?? "–"} s</p>
      <h2>Research scheduling</h2>
      {groups.length === 0 ? <p className="hint">No research tasks queued or finished in the last 24 hours.</p> : (
        <div className="table-wrap"><table className="table">
          <thead><tr><th>Group</th><th>Queued</th><th>Oldest queued</th><th>Finished (24 h)</th><th>Served (total)</th></tr></thead>
          <tbody>{groups.map(([g, v]) => (
            <tr key={g}><td>{g}</td><td>{v.queued}</td><td>{v.queued ? `${v.oldest_queued_hours} h` : "–"}</td><td>{v.finished_24h}</td><td>{p.data!.research_served_total[g] ?? 0}</td></tr>))}</tbody>
        </table></div>
      )}
    </section>
  );
}

function DuplicateRow({ d, onMerged }: { d: Duplicate; onMerged: () => void }) {
  const { onUnauthorized } = useApp();
  const [msg, setMsg] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const merge = async (source: string, target: string, label: string) => {
    if (!window.confirm(`Merge into “${label}”? The other brand becomes inactive and its names become aliases. Nothing is deleted.`)) return;
    setBusy(true); setMsg(null);
    try {
      await apiFetch("/admin/identity/merge", { method: "POST", body: JSON.stringify({ source_brand_id: source, target_brand_id: target }) });
      onMerged();
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) { onUnauthorized(); return; }
      setMsg(err instanceof Error ? err.message : "Merge failed.");
    } finally { setBusy(false); }
  };
  return (
    <li>
      <strong>{d.names[0]}</strong> / <strong>{d.names[1]}</strong> <span className="hint">({d.basis.join(", ")}{d.auto_mergeable ? "; will merge automatically" : ""})</span>{" "}
      <button type="button" className="secondary" disabled={busy} onClick={() => merge(d.brand_b, d.brand_a, d.names[0])}>Keep {d.names[0]}</button>{" "}
      <button type="button" className="secondary" disabled={busy} onClick={() => merge(d.brand_a, d.brand_b, d.names[1])}>Keep {d.names[1]}</button>
      {msg ? <span role="alert" className="form-error"> {msg}</span> : null}
    </li>
  );
}
