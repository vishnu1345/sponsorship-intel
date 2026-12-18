"use client";

import { useCallback, useState } from "react";

import { EmptyState, ErrorState, PageHeader, Pager, Skeleton } from "@/components/ui";
import { ApiError, apiFetch } from "@/lib/api";
import { useApp } from "@/lib/app-context";
import type { Paged } from "@/lib/admin";
import { RESEARCH_KINDS, traceLine, type ResearchSummary, type ResearchTask, type ResearchTaskDetail } from "@/lib/admin-intel";
import { formatDate, pageCount } from "@/lib/leads";
import { useFetch } from "@/lib/use-fetch";

const SIZE = 20;
const STATUSES = ["queued", "running", "succeeded", "no_finding", "skipped", "failed", "cancelled"];

export default function ResearchAdmin() {
  const [page, setPage] = useState(1);
  const [status, setStatus] = useState("");
  const [kind, setKind] = useState("");
  const [selected, setSelected] = useState<string | null>(null);
  const summary = useFetch<ResearchSummary>("/admin/research");
  const qs = new URLSearchParams({ page: String(page), page_size: String(SIZE) });
  if (status) qs.set("status", status);
  if (kind) qs.set("kind", kind);
  const list = useFetch<Paged<ResearchTask>>(`/admin/research/tasks?${qs}`);
  const refresh = () => { summary.reload(); list.reload(); };

  return (
    <>
      <PageHeader title="Research" subtitle="Bounded research tasks planned automatically from pending events, brand gaps and aggregated creator demand. Findings enter the normal pipeline as articles."
        actions={<button type="button" className="secondary" onClick={refresh}>Refresh</button>} />
      {summary.error ? <ErrorState message={summary.error} onRetry={summary.reload} /> : !summary.data ? <Skeleton lines={3} label="Loading summary" /> : (
        <div className="metric-grid" data-testid="research-summary">
          {(["succeeded", "no_finding", "skipped", "failed"] as const).map((k) => (
            <section key={k} className="panel metric"><span className="metric-value">{summary.data!.last_7_days[k]}</span><span className="metric-label">{k.replace("_", " ")} (7 days)</span></section>))}
          <section className="panel metric"><span className="metric-value">{summary.data.last_7_days.articles_ingested}</span><span className="metric-label">Articles found (7 days)</span></section>
          <section className="panel">
            <h2>Creator demand</h2>
            {summary.data.demand.length === 0 ? <p className="hint">No category has enough creators to show (privacy threshold).</p> : (
              <ul className="compact-list">{summary.data.demand.map((d) => <li key={d.category}>{d.category}: {d.creators} creators, {d.leads_per_creator} leads each</li>)}</ul>)}
          </section>
        </div>
      )}
      <RequestForm onCreated={(id) => { refresh(); setSelected(id); }} />
      <div className="filters">
        <label>Status<select value={status} onChange={(e) => { setPage(1); setStatus(e.target.value); }}><option value="">Any</option>{STATUSES.map((s) => <option key={s} value={s}>{s.replace("_", " ")}</option>)}</select></label>
        <label>Kind<select value={kind} onChange={(e) => { setPage(1); setKind(e.target.value); }}><option value="">Any</option>{Object.entries(RESEARCH_KINDS).map(([k, l]) => <option key={k} value={k}>{l}</option>)}</select></label>
      </div>
      {list.error ? <ErrorState message={list.error} onRetry={list.reload} /> : !list.data ? <Skeleton lines={6} label="Loading tasks" /> : list.data.items.length === 0 ? (
        <EmptyState title="No research tasks">The planner adds tasks hourly; you can also request one above.</EmptyState>
      ) : (
        <>
          <div className="table-wrap"><table className="table" data-testid="research-table">
            <thead><tr><th>Task</th><th>Subject</th><th>Status</th><th>Outcome</th><th>Attempts</th><th>Created</th></tr></thead>
            <tbody>{list.data.items.map((t) => (
              <tr key={t.id}>
                <td><button type="button" className="link-button" onClick={() => setSelected(t.id)}>{RESEARCH_KINDS[t.kind] ?? t.kind}</button> <span className="hint">({t.origin})</span></td>
                <td>{t.brand_name ?? String(t.params.label ?? t.params.query ?? (Array.isArray(t.params.names) ? (t.params.names as string[]).join(" / ") : "") ?? "")}</td>
                <td>{t.status.replace("_", " ")}</td>
                <td>{t.summary ?? t.error ?? "–"}</td>
                <td>{t.attempts}</td>
                <td>{formatDate(t.created_at, true)}</td>
              </tr>))}
            </tbody>
          </table></div>
          <Pager page={page} pages={pageCount(list.data.total, SIZE)} onPage={setPage} label="Research tasks" />
        </>
      )}
      {selected ? <TaskPanel id={selected} onClose={() => setSelected(null)} onChanged={refresh} /> : null}
    </>
  );
}

function RequestForm({ onCreated }: { onCreated: (id: string) => void }) {
  const { onUnauthorized } = useApp();
  const [kind, setKind] = useState("brand_discovery");
  const [value, setValue] = useState("");
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<{ ok: boolean; text: string } | null>(null);
  const field = kind === "brand_discovery" ? "query" : kind === "niche_discovery" ? "category" : kind === "brand_enrichment" ? "brand_id" : "event_id";

  const submit = async (e: React.FormEvent) => {
    e.preventDefault(); setBusy(true); setMsg(null);
    try {
      const t = await apiFetch<ResearchTaskDetail>("/admin/research/tasks", { method: "POST", body: JSON.stringify({ kind, [field]: value.trim() }) });
      setMsg({ ok: true, text: "Task queued; the research worker picks it up at its next cycle." }); setValue(""); onCreated(t.id);
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) { onUnauthorized(); return; }
      setMsg({ ok: false, text: err instanceof ApiError && err.status === 409 ? "An identical task is already queued or running." : err instanceof Error ? err.message : "Could not queue the task." });
    } finally { setBusy(false); }
  };

  return (
    <form className="panel" onSubmit={submit} aria-labelledby="req-title">
      <h2 id="req-title">Request an investigation</h2>
      <p className="hint">Use public terms only (brand names, categories); never paste creator details.</p>
      <div className="filters">
        <label>Kind<select value={kind} onChange={(e) => { setKind(e.target.value); setValue(""); }}>
          <option value="brand_discovery">Global discovery (query)</option><option value="niche_discovery">Category discovery (category id)</option>
          <option value="brand_enrichment">Enrich brand (brand id)</option><option value="event_investigation">Investigate event (event id)</option>
          <option value="opportunity_validation">Validate opportunity (event id)</option>
        </select></label>
        <label className="grow">{field.replace("_", " ")}<input required value={value} maxLength={160} onChange={(e) => setValue(e.target.value)} /></label>
        <button type="submit" disabled={busy || !value.trim()}>{busy ? "Queuing…" : "Queue task"}</button>
      </div>
      {msg ? <p role={msg.ok ? "status" : "alert"} className={msg.ok ? "success-note" : "form-error"}>{msg.text}</p> : null}
    </form>
  );
}

function TaskPanel({ id, onClose, onChanged }: { id: string; onClose: () => void; onChanged: () => void }) {
  const { onUnauthorized } = useApp();
  const detail = useFetch<ResearchTaskDetail>(`/admin/research/tasks/${id}`);
  const [err, setErr] = useState<string | null>(null);
  const reload = detail.reload;
  const cancel = useCallback(async () => {
    setErr(null);
    try { await apiFetch(`/admin/research/tasks/${id}/cancel`, { method: "POST", body: "{}" }); reload(); onChanged(); }
    catch (e) {
      if (e instanceof ApiError && e.status === 401) { onUnauthorized(); return; }
      setErr(e instanceof Error ? e.message : "Could not cancel.");
    }
  }, [id, onChanged, onUnauthorized, reload]);
  const d = detail.data;
  const rejected = d?.result.rejected ?? {};
  return (
    <section className="panel" data-testid="research-detail" aria-labelledby="task-title">
      <div className="actions"><h2 id="task-title">{d ? RESEARCH_KINDS[d.kind] ?? d.kind : "Task"}</h2><button type="button" className="secondary" onClick={onClose}>Close</button></div>
      {detail.error ? <ErrorState message={detail.error} onRetry={reload} /> : !d ? <Skeleton lines={4} label="Loading task" /> : (
        <>
          <p><strong>{d.status.replace("_", " ")}</strong>: {d.summary ?? d.error ?? "–"} <span className="hint">({d.attempts} attempt(s), priority {d.priority}, {d.origin})</span></p>
          {d.status === "queued" ? <p><button type="button" className="secondary" onClick={cancel}>Cancel task</button></p> : null}
          {err ? <p role="alert" className="form-error">{err}</p> : null}
          {Object.keys(rejected).length ? <p className="hint">Not used: {Object.entries(rejected).map(([k, n]) => `${k.replace(/_/g, " ")} ×${n}`).join(", ")}</p> : null}
          <h3>Tool usage</h3>
          {(d.result.trace ?? []).length === 0 ? <p className="hint">No tool calls recorded.</p> : (
            <ol className="compact-list">{(d.result.trace ?? []).map((t, i) => <li key={i}>{traceLine(t)}</li>)}</ol>)}
          {d.articles.length ? (<><h3>Articles added</h3><ul className="compact-list">{d.articles.map((a) => (
            <li key={a.id}><a href={a.url} target="_blank" rel="noopener noreferrer nofollow">{a.title}</a> <span className="hint">{formatDate(a.published_at)} · {a.processing_status} · {a.linked_brands} brand link(s)</span></li>))}</ul></>) : null}
          {d.agent_run ? (<><h3>Agent run</h3><p className="hint">{String(d.agent_run.status)} ({String(d.agent_run.termination_reason)}) · {String(d.agent_run.tool_call_count)} tool calls · {String(d.agent_run.model_call_count)} model calls</p>
            <ol className="compact-list">{(d.agent_steps ?? []).map((s) => <li key={s.sequence}>{s.step_type} {s.tool_name ?? ""} · {s.status}</li>)}</ol></>) : null}
        </>
      )}
    </section>
  );
}
