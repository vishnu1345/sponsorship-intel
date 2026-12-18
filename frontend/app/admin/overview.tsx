"use client";

import Link from "next/link";

import { ErrorState, PageHeader, Skeleton } from "@/components/ui";
import { JOB_LABELS, type Job, type Paged } from "@/lib/admin";
import { formatDate } from "@/lib/leads";
import { useFetch } from "@/lib/use-fetch";

type Overview = {
  brands: { total: number; active: number };
  sources: { total: number; active: number };
  creators: number;
  administrators: number;
  active_jobs: Job[];
};
type Audit = { id: string; actor: string; action: string; target_type: string; target_id: string | null; details: Record<string, unknown>; created_at: string };

export default function AdminOverview() {
  const ov = useFetch<Overview>("/admin/overview");
  const audit = useFetch<Paged<Audit>>("/admin/audit?page_size=10");
  if (ov.error) return <><PageHeader title="Admin overview" /><ErrorState message={ov.error} onRetry={ov.reload} /></>;
  if (!ov.data) return <><PageHeader title="Admin overview" /><Skeleton lines={5} label="Loading overview" /></>;
  const o = ov.data;
  return (
    <>
      <PageHeader title="Admin overview" subtitle="Platform-wide data. Every action here is recorded in the audit log." />
      <section className="metric-grid" aria-label="Platform counts">
        <div className="metric"><p className="metric-value">{o.brands.active}<span className="of"> / {o.brands.total}</span></p><p className="metric-label">Active brands</p><p className="metric-def"><Link href="/admin/brands">Manage brands</Link></p></div>
        <div className="metric"><p className="metric-value">{o.sources.active}<span className="of"> / {o.sources.total}</span></p><p className="metric-label">Active sources</p><p className="metric-def"><Link href="/admin/sources">Manage sources</Link></p></div>
        <div className="metric"><p className="metric-value">{o.creators}</p><p className="metric-label">Active accounts</p></div>
        <div className="metric"><p className="metric-value">{o.active_jobs.length}</p><p className="metric-label">Jobs in progress</p><p className="metric-def"><Link href="/admin/jobs">Jobs</Link></p></div>
      </section>
      {o.active_jobs.length > 0 ? (
        <section className="panel" aria-labelledby="aj"><h2 id="aj">Running now</h2>
          <ul className="compact-list">{o.active_jobs.map((j) => <li key={j.id}><div className="compact-main"><span className="compact-title">{JOB_LABELS[j.kind].title}</span><p className="hint">{j.status} · queued {formatDate(j.created_at, true)}</p></div></li>)}</ul>
        </section>
      ) : null}
      <section className="panel" aria-labelledby="au"><h2 id="au">Recent admin activity</h2>
        {audit.error ? <ErrorState message={audit.error} onRetry={audit.reload} /> : !audit.data ? <Skeleton lines={4} label="Loading activity" /> : audit.data.items.length === 0 ? <p className="hint">No activity recorded yet.</p> : (
          <table className="table"><thead><tr><th>When</th><th>Who</th><th>Action</th><th>Target</th></tr></thead>
            <tbody>{audit.data.items.map((a) => (
              <tr key={a.id}><td>{formatDate(a.created_at, true)}</td><td>{a.actor}</td><td>{a.action}</td><td>{a.target_type}{a.target_id ? ` · ${a.target_id.slice(0, 8)}` : ""}</td></tr>
            ))}</tbody></table>
        )}
      </section>
    </>
  );
}
