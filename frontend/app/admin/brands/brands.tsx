"use client";

import { useState } from "react";

import AdminForm, { adminWrite, type FieldDef } from "@/components/admin-form";
import { BrandLogo, EmptyState, ErrorState, PageHeader, Pager, Skeleton } from "@/components/ui";
import { ApiError } from "@/lib/api";
import { useApp } from "@/lib/app-context";
import { changedFields, parseList, type Paged } from "@/lib/admin";
import { formatDate, pageCount } from "@/lib/leads";
import { useFetch } from "@/lib/use-fetch";

type Brand = { id: string; name: string; description: string | null; website: string | null; logo_url: string | null; country_code: string | null;
  is_active: boolean; discovery_method: string; aliases: string[]; canonical_domain: string | null; updated_at: string };

const SIZE = 10;
const FIELDS: FieldDef[] = [
  { name: "name", label: "Name", required: true },
  { name: "website", label: "Website", type: "url", hint: "Public https URL" },
  { name: "logo_url", label: "Logo URL", type: "url" },
  { name: "country_code", label: "Country code", hint: "Two letters, e.g. IN" },
  { name: "aliases", label: "Aliases", hint: "Comma separated" },
  { name: "description", label: "Description", type: "textarea" },
];
const toValues = (b: Brand | null): Record<string, string> => ({ name: b?.name ?? "", website: b?.website ?? "", logo_url: b?.logo_url ?? "",
  country_code: b?.country_code ?? "", aliases: (b?.aliases ?? []).join(", "), description: b?.description ?? "" });
function toBody(v: Record<string, string>) {
  const nul = (s: string) => (s.trim() ? s.trim() : null);
  return { name: v.name.trim(), website: nul(v.website), logo_url: nul(v.logo_url), country_code: nul(v.country_code)?.toUpperCase() ?? null,
    aliases: parseList(v.aliases), description: nul(v.description) };
}

export default function Brands() {
  const { onUnauthorized } = useApp();
  const [q, setQ] = useState("");
  const [applied, setApplied] = useState("");
  const [showInactive, setShowInactive] = useState(true);
  const [page, setPage] = useState(1);
  const [editing, setEditing] = useState<Brand | "new" | null>(null);
  const [msg, setMsg] = useState<string | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const params = new URLSearchParams({ page: String(page), page_size: String(SIZE), include_inactive: String(showInactive) });
  if (applied) params.set("q", applied);
  const list = useFetch<Paged<Brand>>(`/admin/brands?${params}`);

  async function toggle(b: Brand) {
    setErr(null); setMsg(null);
    try {
      await adminWrite("PATCH", `/admin/brands/${b.id}`, { is_active: !b.is_active });
      setMsg(`${b.name} is now ${b.is_active ? "inactive" : "active"}.`); list.reload();
    } catch (e) {
      if (e instanceof ApiError && e.status === 401) onUnauthorized(); else setErr(e instanceof Error ? e.message : "Could not update the brand.");
    }
  }

  async function save(values: Record<string, string>) {
    const body = toBody(values);
    if (editing === "new") await adminWrite("POST", "/admin/brands", body);
    else if (editing) {
      const diff = changedFields(toBody(toValues(editing)), body);
      if (Object.keys(diff).length) await adminWrite("PATCH", `/admin/brands/${editing.id}`, diff);
    }
    setMsg(editing === "new" ? "Brand created." : "Brand updated."); setEditing(null); list.reload();
  }

  return (
    <>
      <PageHeader title="Brands" subtitle="Brand registry. Names and websites are validated and de-duplicated exactly as through the API."
        actions={<button type="button" onClick={() => { setEditing("new"); setMsg(null); }}>Add brand</button>} />
      {editing ? <AdminForm key={editing === "new" ? "new" : editing.id} title={editing === "new" ? "Add brand" : `Edit ${editing.name}`} fields={FIELDS}
        initial={toValues(editing === "new" ? null : editing)} submitLabel={editing === "new" ? "Create brand" : "Save changes"} onSubmit={save} onCancel={() => setEditing(null)} /> : null}
      <form className="filters" role="search" aria-label="Search brands" onSubmit={(e) => { e.preventDefault(); setApplied(q.trim()); setPage(1); }}>
        <label className="grow">Search<input type="search" value={q} maxLength={100} onChange={(e) => setQ(e.target.value)} placeholder="Name or alias" /></label>
        <label className="check inline-check"><input type="checkbox" checked={showInactive} onChange={(e) => { setShowInactive(e.target.checked); setPage(1); }} /> Include inactive</label>
        <button type="submit" className="secondary">Search</button>
      </form>
      {msg ? <p role="status" className="success-note">{msg}</p> : null}
      {err ? <p role="alert" className="form-error">{err}</p> : null}
      {list.error ? <ErrorState message={list.error} onRetry={list.reload} /> : !list.data ? <Skeleton lines={6} label="Loading brands" /> : list.data.items.length === 0 ? (
        <EmptyState title="No brands found">{applied ? "Try a different search." : "Add the first brand above."}</EmptyState>
      ) : (
        <>
          <p className="hint" aria-live="polite">{list.data.total} {list.data.total === 1 ? "brand" : "brands"}</p>
          <div className="table-wrap"><table className="table" data-testid="brands-table">
            <thead><tr><th>Brand</th><th>Domain</th><th>Origin</th><th>Updated</th><th>Status</th><th><span className="visually-hidden">Actions</span></th></tr></thead>
            <tbody>{list.data.items.map((b) => (
              <tr key={b.id} className={b.is_active ? "" : "inactive-row"}>
                <td><span className="cell-brand"><BrandLogo name={b.name} url={b.logo_url} /> <strong>{b.name}</strong></span></td>
                <td>{b.canonical_domain ?? "—"}</td><td>{b.discovery_method}</td><td>{formatDate(b.updated_at)}</td>
                <td><span className={`status ${b.is_active ? "status-succeeded" : "status-failed"}`}>{b.is_active ? "Active" : "Inactive"}</span></td>
                <td className="actions">
                  <button type="button" className="secondary" onClick={() => { setEditing(b); setMsg(null); }} aria-label={`Edit ${b.name}`}>Edit</button>{" "}
                  <button type="button" className="secondary" onClick={() => toggle(b)} aria-label={`${b.is_active ? "Deactivate" : "Activate"} ${b.name}`}>{b.is_active ? "Deactivate" : "Activate"}</button>
                </td>
              </tr>
            ))}</tbody></table></div>
          <Pager page={page} pages={pageCount(list.data.total, SIZE)} label="Brand pages" onPage={setPage} />
        </>
      )}
    </>
  );
}
