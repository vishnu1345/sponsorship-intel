"use client";

import { useState } from "react";

import AdminForm, { adminWrite, type FieldDef } from "@/components/admin-form";
import { EmptyState, ErrorState, PageHeader, Pager, Skeleton } from "@/components/ui";
import { ApiError } from "@/lib/api";
import { useApp } from "@/lib/app-context";
import { SOURCE_TYPES, changedFields, type Paged } from "@/lib/admin";
import { formatDate, pageCount } from "@/lib/leads";
import { useFetch } from "@/lib/use-fetch";

type Source = { id: string; name: string; homepage_url: string; source_type: string; source_url: string; language: string; country_code: string | null;
  description: string | null; priority: number; is_active: boolean; origin: string;
  crawl: { last_attempted_at: string | null; last_successful_at: string | null; consecutive_failures: number; last_run_status: string | null;
    last_run_articles_inserted: number | null; last_run_error: string | null } };

const SIZE = 10;
const FIELDS: FieldDef[] = [
  { name: "name", label: "Name", required: true },
  { name: "homepage_url", label: "Homepage URL", type: "url", required: true },
  { name: "source_type", label: "Type", type: "select", options: SOURCE_TYPES },
  { name: "source_url", label: "Feed / source URL", type: "url", required: true, hint: "Public https URL" },
  { name: "language", label: "Language", hint: "e.g. en" },
  { name: "country_code", label: "Country code", hint: "Two letters, e.g. IN" },
  { name: "priority", label: "Priority (0–100)", type: "number" },
  { name: "description", label: "Description", type: "textarea" },
];
const toValues = (s: Source | null): Record<string, string> => ({ name: s?.name ?? "", homepage_url: s?.homepage_url ?? "", source_type: s?.source_type ?? "rss",
  source_url: s?.source_url ?? "", language: s?.language ?? "en", country_code: s?.country_code ?? "", priority: String(s?.priority ?? 50), description: s?.description ?? "" });
function toBody(v: Record<string, string>) {
  const nul = (x: string) => (x.trim() ? x.trim() : null);
  const pr = v.priority.trim();
  return { name: v.name.trim(), homepage_url: v.homepage_url.trim(), source_type: v.source_type, source_url: v.source_url.trim(), language: v.language.trim() || "en",
    country_code: nul(v.country_code)?.toUpperCase() ?? null, priority: /^\d+$/.test(pr) ? Number(pr) : pr, description: nul(v.description) };
}

export default function Sources() {
  const { onUnauthorized } = useApp();
  const [q, setQ] = useState("");
  const [applied, setApplied] = useState("");
  const [type, setType] = useState("");
  const [active, setActive] = useState("");
  const [failing, setFailing] = useState(false);
  const [page, setPage] = useState(1);
  const [editing, setEditing] = useState<Source | "new" | null>(null);
  const [msg, setMsg] = useState<string | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const params = new URLSearchParams({ page: String(page), page_size: String(SIZE) });
  if (applied) params.set("q", applied);
  if (type) params.set("source_type", type);
  if (active) params.set("is_active", active);
  if (failing) params.set("failing", "true");
  const list = useFetch<Paged<Source>>(`/admin/sources?${params}`);
  const reset = (fn: () => void) => { fn(); setPage(1); };

  async function toggle(s: Source) {
    setErr(null); setMsg(null);
    try {
      await adminWrite("PATCH", `/admin/sources/${s.id}`, { is_active: !s.is_active });
      setMsg(`${s.name} is now ${s.is_active ? "inactive and will not be crawled" : "active"}.`); list.reload();
    } catch (e) {
      if (e instanceof ApiError && e.status === 401) onUnauthorized(); else setErr(e instanceof Error ? e.message : "Could not update the source.");
    }
  }

  async function save(values: Record<string, string>) {
    const body = toBody(values);
    if (editing === "new") await adminWrite("POST", "/admin/sources", body);
    else if (editing) {
      const diff = changedFields(toBody(toValues(editing)), body);
      if (Object.keys(diff).length) await adminWrite("PATCH", `/admin/sources/${editing.id}`, diff);
    }
    setMsg(editing === "new" ? "Source created." : "Source updated."); setEditing(null); list.reload();
  }

  return (
    <>
      <PageHeader title="Sources" subtitle="Feeds and pages the crawler reads. Only public sources; robots.txt and rate limits always apply."
        actions={<button type="button" onClick={() => { setEditing("new"); setMsg(null); }}>Add source</button>} />
      {editing ? <AdminForm key={editing === "new" ? "new" : editing.id} title={editing === "new" ? "Add source" : `Edit ${editing.name}`} fields={FIELDS}
        initial={toValues(editing === "new" ? null : editing)} submitLabel={editing === "new" ? "Create source" : "Save changes"} onSubmit={save} onCancel={() => setEditing(null)} /> : null}
      <form className="filters" role="search" aria-label="Search sources" onSubmit={(e) => { e.preventDefault(); reset(() => setApplied(q.trim())); }}>
        <label className="grow">Search<input type="search" value={q} maxLength={100} onChange={(e) => setQ(e.target.value)} placeholder="Name or URL" /></label>
        <label>Type<select value={type} onChange={(e) => reset(() => setType(e.target.value))}><option value="">All types</option>{SOURCE_TYPES.map((t) => <option key={t} value={t}>{t}</option>)}</select></label>
        <label>Status<select value={active} onChange={(e) => reset(() => setActive(e.target.value))}><option value="">Any</option><option value="true">Active</option><option value="false">Inactive</option></select></label>
        <label className="check inline-check"><input type="checkbox" checked={failing} onChange={(e) => reset(() => setFailing(e.target.checked))} /> Failing only</label>
        <button type="submit" className="secondary">Search</button>
      </form>
      {msg ? <p role="status" className="success-note">{msg}</p> : null}
      {err ? <p role="alert" className="form-error">{err}</p> : null}
      {list.error ? <ErrorState message={list.error} onRetry={list.reload} /> : !list.data ? <Skeleton lines={6} label="Loading sources" /> : list.data.items.length === 0 ? (
        <EmptyState title="No sources found">{applied || type || active || failing ? "Try different filters." : "Add the first source above."}</EmptyState>
      ) : (
        <>
          <p className="hint" aria-live="polite">{list.data.total} {list.data.total === 1 ? "source" : "sources"}</p>
          <div className="table-wrap"><table className="table" data-testid="sources-table">
            <thead><tr><th>Source</th><th>Type</th><th>Priority</th><th>Last crawl</th><th>Status</th><th><span className="visually-hidden">Actions</span></th></tr></thead>
            <tbody>{list.data.items.map((s) => (
              <tr key={s.id} className={s.is_active ? "" : "inactive-row"}>
                <td><strong>{s.name}</strong><br /><span className="hint url-cell">{s.source_url}</span></td>
                <td>{s.source_type}</td><td>{s.priority}</td>
                <td>
                  {s.crawl.last_attempted_at ? <>{formatDate(s.crawl.last_attempted_at, true)}<br /><span className="hint">{s.crawl.last_run_status ?? "—"}{s.crawl.last_run_articles_inserted !== null ? ` · ${s.crawl.last_run_articles_inserted} new` : ""}</span></> : <span className="hint">Never crawled</span>}
                  {s.crawl.consecutive_failures > 0 ? <><br /><span className="form-error">{s.crawl.consecutive_failures} failure{s.crawl.consecutive_failures === 1 ? "" : "s"} in a row{s.crawl.last_run_error ? `: ${s.crawl.last_run_error}` : ""}</span></> : null}
                </td>
                <td><span className={`status ${s.is_active ? "status-succeeded" : "status-failed"}`}>{s.is_active ? "Active" : "Inactive"}</span></td>
                <td className="actions">
                  <button type="button" className="secondary" onClick={() => { setEditing(s); setMsg(null); }} aria-label={`Edit ${s.name}`}>Edit</button>{" "}
                  <button type="button" className="secondary" onClick={() => toggle(s)} aria-label={`${s.is_active ? "Deactivate" : "Activate"} ${s.name}`}>{s.is_active ? "Deactivate" : "Activate"}</button>
                </td>
              </tr>
            ))}</tbody></table></div>
          <Pager page={page} pages={pageCount(list.data.total, SIZE)} label="Source pages" onPage={setPage} />
        </>
      )}
    </>
  );
}
