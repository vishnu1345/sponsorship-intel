"use client";

import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { useEffect, useState } from "react";

import { BrandLogo, EmptyState, ErrorState, PageHeader, Pager, Skeleton } from "@/components/ui";
import { ApiError, apiFetch } from "@/lib/api";
import { useApp } from "@/lib/app-context";
import type { RelationshipPage } from "@/lib/dashboard";
import { CRM_STAGES, formatDate, pageCount } from "@/lib/leads";

const SIZE = 10;
const OUTCOME_LABELS: Record<string, string> = {
  contacted: "Contacted", awaiting_response: "Awaiting response", replied: "Replied", deal_secured: "Deal secured",
  declined: "Declined", no_response: "No response", not_pursued: "Not pursued",
};

export default function Relationships() {
  const { onUnauthorized } = useApp();
  const initial = useSearchParams().get("stage") ?? "";
  const [stage, setStage] = useState(CRM_STAGES.some((s) => s.value === initial) ? initial : "");
  const [page, setPage] = useState(1);
  const [tick, setTick] = useState(0);
  const key = `${stage}|${page}|${tick}`;
  const [res, setRes] = useState<{ key: string; data: RelationshipPage | null; error: string | null } | null>(null);

  useEffect(() => {
    let cancelled = false;
    const p = new URLSearchParams({ page: String(page), page_size: String(SIZE) });
    if (stage) p.set("stage", stage);
    apiFetch<RelationshipPage>(`/creators/me/relationships?${p}`)
      .then((d) => !cancelled && setRes({ key, data: d, error: null }))
      .catch((err) => {
        if (cancelled) return;
        if (err instanceof ApiError && err.status === 401) onUnauthorized();
        else setRes({ key, data: null, error: err instanceof Error ? err.message : "Could not load relationships." });
      });
    return () => { cancelled = true; };
  }, [stage, page, key, onUnauthorized]);

  const loading = res?.key !== key;
  const data = res?.data ?? null;
  return (
    <>
      <PageHeader title="Brand relationships" subtitle="Every brand you have tracked in your CRM, with the opportunities and outcomes you recorded." />
      <form className="filters" onSubmit={(e) => e.preventDefault()} aria-label="Filter relationships">
        <label>
          Stage
          <select value={stage} onChange={(e) => { setStage(e.target.value); setPage(1); }}>
            <option value="">All stages</option>
            {CRM_STAGES.map((s) => <option key={s.value} value={s.value}>{s.label}</option>)}
          </select>
        </label>
      </form>
      {loading && !data && !res?.error ? <Skeleton lines={6} label="Loading relationships" /> : null}
      {!loading && res?.error ? <ErrorState message={res.error} onRetry={() => setTick((t) => t + 1)} /> : null}
      {data && data.items.length === 0 ? (
        <EmptyState title={stage ? "No brands at this stage" : "No tracked brands yet"}>
          {stage ? "Try another stage." : <>Set a CRM stage on an opportunity and the brand appears here. <Link href="/dashboard/opportunities">Browse opportunities</Link></>}
        </EmptyState>
      ) : null}
      {data && data.items.length > 0 ? (
        <>
          <p className="hint" aria-live="polite">{data.total} {data.total === 1 ? "brand" : "brands"}</p>
          <ul className="opp-list">
            {data.items.map((r) => (
              <li key={r.relationship_id} className="opp-card" data-testid="relationship-card">
                <div className="opp-top">
                  <BrandLogo name={r.brand.name} url={r.brand.logo_url} />
                  <div className="opp-title">
                    <h3>{r.brand.name}</h3>
                    <p className="hint">
                      {r.opportunity_count} {r.opportunity_count === 1 ? "opportunity" : "opportunities"} · {r.note_count} {r.note_count === 1 ? "note" : "notes"}
                    </p>
                  </div>
                  <span className="tag">{r.stage_label}</span>
                </div>
                <p className="hint">
                  {r.first_contacted_at ? `First contacted ${formatDate(r.first_contacted_at)}` : "Not contacted yet"}
                  {r.last_contacted_at ? ` · last contact ${formatDate(r.last_contacted_at)}` : ""}
                </p>
                {r.outcomes.length > 0 ? (
                  <p className="tags">{r.outcomes.map((o) => <span key={o} className="tag">Reported: {OUTCOME_LABELS[o] ?? o}</span>)}</p>
                ) : null}
                {r.best_lead_id ? (
                  <p><Link className="button-link" href={`/dashboard/opportunities/${r.best_lead_id}`}>Open best opportunity</Link></p>
                ) : null}
              </li>
            ))}
          </ul>
          <Pager page={page} pages={pageCount(data.total, SIZE)} label="Relationship pages" onPage={setPage} />
        </>
      ) : null}
    </>
  );
}
