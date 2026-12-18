"use client";

import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { useCallback, useEffect, useState } from "react";

import { BrandLogo, EmptyState, ErrorState, PageHeader, Pager, Skeleton } from "@/components/ui";
import { ApiError, apiFetch } from "@/lib/api";
import { useApp } from "@/lib/app-context";
import {
  CRM_STAGES,
  DEFAULT_FILTERS,
  KIND_INFO,
  SIGNAL_LABELS,
  STATUS_LABELS,
  conciseReason,
  formatScore,
  leadsQuery,
  pageCount,
  referenceDateText,
  signalLabel,
  type LeadFilters,
  type LeadPage,
  type LeadSummary,
} from "@/lib/leads";

export default function Opportunities() {
  const { onUnauthorized } = useApp();
  const params = useSearchParams();
  const [filters, setFilters] = useState<LeadFilters>({ ...DEFAULT_FILTERS, unread: params.get("unread") === "1" });
  const [searchText, setSearchText] = useState("");
  const [result, setResult] = useState<{ key: string; data: LeadPage | null; error: string | null } | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);
  const [reloadKey, setReloadKey] = useState(0);

  const requestKey = `${leadsQuery(filters)}#${reloadKey}`;
  useEffect(() => {
    let cancelled = false;
    apiFetch<LeadPage>(leadsQuery(filters))
      .then((page) => !cancelled && setResult({ key: requestKey, data: page, error: null }))
      .catch((err) => {
        if (cancelled) return;
        if (err instanceof ApiError && err.status === 401) onUnauthorized();
        else setResult((prev) => ({ key: requestKey, data: prev?.data ?? null,
          error: err instanceof Error ? err.message : "Could not load opportunities." }));
      });
    return () => {
      cancelled = true;
    };
  }, [filters, requestKey, onUnauthorized]);
  const loading = result?.key !== requestKey;
  const data = result?.data ?? null;
  const error = loading ? null : result?.error ?? null;

  const update = (patch: Partial<LeadFilters>) => setFilters((f) => ({ ...f, page: 1, ...patch }));
  const setRead = useCallback(async (lead: LeadSummary, read: boolean) => {
    setActionError(null);
    try {
      await apiFetch(`/creators/me/leads/${lead.id}/${read ? "read" : "unread"}`, { method: "POST" });
      setReloadKey((k) => k + 1);
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) onUnauthorized();
      else setActionError(err instanceof Error ? err.message : "Could not update the opportunity.");
    }
  }, [onUnauthorized]);
  const markAllRead = useCallback(async () => {
    setActionError(null);
    try {
      await apiFetch("/creators/me/leads/read-all", { method: "POST" });
      setReloadKey((k) => k + 1);
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) onUnauthorized();
      else setActionError(err instanceof Error ? err.message : "Could not mark opportunities as read.");
    }
  }, [onUnauthorized]);

  const feedback = useCallback(
    async (lead: LeadSummary, action: "save" | "unsave" | "dismiss" | "restore") => {
      setActionError(null);
      try {
        await apiFetch(`/creators/me/leads/${lead.id}/feedback`, { method: "POST", body: JSON.stringify({ action }) });
        setReloadKey((k) => k + 1);
      } catch (err) {
        if (err instanceof ApiError && err.status === 401) onUnauthorized();
        else setActionError(err instanceof Error ? err.message : "Could not update the opportunity.");
      }
    },
    [onUnauthorized],
  );

  const pages = data ? pageCount(data.total) : 1;
  const filtered = filters.status !== "open" || !!filters.signal_type || !!filters.crm_stage || !!filters.q.trim() || filters.unread;

  return (
    <section aria-labelledby="opps-heading" className="opps">
      <PageHeader
        title="Opportunities"
        subtitle="Brand events ranked for your profile. The score (0–100) is an experimental ranking indicator, not a probability of getting a sponsorship."
        actions={<button type="button" className="secondary" onClick={markAllRead}>Mark all as read</button>}
      />
      <h2 id="opps-heading" className="visually-hidden">Opportunity list</h2>

      <form className="filters" onSubmit={(e) => { e.preventDefault(); update({ q: searchText }); }} role="search" aria-label="Search and filter opportunities">
        <label className="grow">
          Search
          <input type="search" value={searchText} onChange={(e) => setSearchText(e.target.value)} maxLength={100}
                 placeholder="Brand or event" />
        </label>
        <label>
          Show
          <select value={filters.status} onChange={(e) => update({ status: e.target.value as LeadFilters["status"] })}>
            <option value="open">Active and saved</option>
            <option value="saved">Saved</option>
            <option value="dismissed">Dismissed</option>
            <option value="expired">Expired</option>
            <option value="all">All</option>
          </select>
        </label>
        <label>
          Signal
          <select value={filters.signal_type} onChange={(e) => update({ signal_type: e.target.value })}>
            <option value="">All signals</option>
            {Object.entries(SIGNAL_LABELS).filter(([k]) => k !== "other").map(([k, v]) => (
              <option key={k} value={k}>{v}</option>
            ))}
          </select>
        </label>
        <label>
          CRM stage
          <select value={filters.crm_stage} onChange={(e) => update({ crm_stage: e.target.value as LeadFilters["crm_stage"] })}>
            <option value="">All stages</option>
            {CRM_STAGES.map((s) => <option key={s.value} value={s.value}>{s.label}</option>)}
          </select>
        </label>
        <label>
          Sort by
          <select value={filters.sort} onChange={(e) => update({ sort: e.target.value as LeadFilters["sort"] })}>
            <option value="score">Ranking score</option>
            <option value="recent">Most recent</option>
            <option value="freshness">Freshness</option>
            <option value="intent">Sponsorship intent</option>
          </select>
        </label>
        <label className="check inline-check">
          <input type="checkbox" checked={filters.unread} onChange={(e) => update({ unread: e.target.checked })} />
          Unread only
        </label>
        <button type="submit" className="secondary">Search</button>
        {filtered ? (
          <button type="button" className="secondary" onClick={() => { setSearchText(""); setFilters(DEFAULT_FILTERS); }}>Clear filters</button>
        ) : null}
      </form>

      {actionError && <p role="alert" className="form-error">{actionError}</p>}

      {loading && !data ? (
        <Skeleton lines={8} label="Loading opportunities" />
      ) : error ? (
        <ErrorState message={error} onRetry={() => setReloadKey((k) => k + 1)} />
      ) : data && data.items.length === 0 ? (
        <div data-testid="opps-empty">
          <EmptyState title="No opportunities to show">
            {!filtered
              ? "Recommendations appear here after reviewed brand events match your profile. Matching runs daily."
              : "Nothing matches these filters. Try widening them."}
          </EmptyState>
        </div>
      ) : data ? (
        <>
          <p className="hint" aria-live="polite">
            {data.total} {data.total === 1 ? "opportunity" : "opportunities"}{loading ? " · updating…" : ""}
          </p>
          <ul className="opp-list">
            {data.items.map((lead) => <OpportunityCard key={lead.id} lead={lead} onFeedback={feedback} onRead={setRead} />)}
          </ul>
          <Pager page={filters.page} pages={pages} label="Opportunity pages" onPage={(p) => setFilters((f) => ({ ...f, page: p }))} />
        </>
      ) : null}
    </section>
  );
}

function OpportunityCard({ lead, onFeedback, onRead }: {
  lead: LeadSummary;
  onFeedback: (lead: LeadSummary, action: "save" | "unsave" | "dismiss" | "restore") => void;
  onRead: (lead: LeadSummary, read: boolean) => void;
}) {
  const kind = KIND_INFO[lead.opportunity_kind];
  const date = referenceDateText(lead.freshness);
  const reason = conciseReason(lead.reasons);
  return (
    <li className={`opp-card kind-${lead.opportunity_kind}${lead.read ? "" : " unread"}`} data-testid="opportunity-card">
      <div className="opp-top">
        <BrandLogo name={lead.brand.name} url={lead.brand.logo_url} />
        <div className="opp-title">
          <p className="opp-brand">{lead.brand.name}</p>
          <h3>{!lead.read ? <span className="dot" role="img" aria-label="Unread" /> : null} {lead.event.title}</h3>
        </div>
        <div className="opp-score" title={lead.score_note}>
          <span className="score-value">{formatScore(lead.score)}</span>
          <span className="score-label">ranking score</span>
          <span className={`tier tier-${lead.tier}`}>{lead.tier}</span>
        </div>
      </div>
      <p className="tags">
        <span className={`kind-badge kind-${lead.opportunity_kind}`} title={kind.description}>{kind.label}</span>
        <span className="tag">{signalLabel(lead.event.signal_type)}</span>
        <span className="tag" title={date.known ? "Known event date" : "Fallback date: no event date is known"}>{date.text}</span>
        <span className="tag">CRM: {lead.crm.stage_label}</span>
        {lead.status !== "active" && <span className="tag">{STATUS_LABELS[lead.status]}</span>}
      </p>
      {lead.event.description && <p className="opp-desc">{lead.event.description}</p>}
      {reason && <p className="opp-reason"><strong>Why:</strong> {reason}</p>}
      <p className={lead.sponsorship_confirmed ? "confirm confirmed" : "confirm"}>
        {lead.sponsorship_confirmed ? "✓ " : ""}{lead.sponsorship_note}
      </p>
      <div className="opp-actions">
        <Link className="button-link" href={`/dashboard/opportunities/${lead.id}`}
          aria-label={`View details: ${lead.event.title}`}>View details</Link>
        {lead.status === "saved" ? (
          <button type="button" className="secondary" onClick={() => onFeedback(lead, "unsave")}>Unsave</button>
        ) : lead.status !== "dismissed" ? (
          <button type="button" className="secondary" onClick={() => onFeedback(lead, "save")}>Save</button>
        ) : null}
        {lead.status === "dismissed" ? (
          <button type="button" className="secondary" onClick={() => onFeedback(lead, "restore")}>Restore</button>
        ) : (
          <button type="button" className="secondary" onClick={() => onFeedback(lead, "dismiss")}>Dismiss</button>
        )}
        <button type="button" className="secondary" onClick={() => onRead(lead, !lead.read)}>{lead.read ? "Mark unread" : "Mark read"}</button>
      </div>
    </li>
  );
}
