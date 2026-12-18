"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";

import { EmptyState, ErrorState, PageHeader, Pager, Skeleton } from "@/components/ui";
import { ApiError, apiFetch } from "@/lib/api";
import { useApp } from "@/lib/app-context";
import { JOB_LABELS, MAX_POLLS, POLL_INTERVAL_MS, isActive, resultSummary, shouldKeepPolling, type Job, type Paged } from "@/lib/admin";
import { formatDate, pageCount } from "@/lib/leads";
import { useFetch } from "@/lib/use-fetch";

const SIZE = 10;

export default function Jobs() {
  const { onUnauthorized } = useApp();
  const [page, setPage] = useState(1);
  const list = useFetch<Paged<Job>>(`/admin/jobs?page=${page}&page_size=${SIZE}`);
  const [force, setForce] = useState(false);
  const [busy, setBusy] = useState<Job["kind"] | null>(null);
  const [notice, setNotice] = useState<{ kind: "ok" | "err"; text: string } | null>(null);
  const [polls, setPolls] = useState(0);
  const reload = list.reload;

  const items = useMemo(() => list.data?.items ?? [], [list.data]);
  const anyActive = items.some(isActive);

  // Bounded polling: only while a job is queued/running, every few seconds, at most MAX_POLLS times per trigger/refresh.
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);
  useEffect(() => {
    if (timer.current) clearTimeout(timer.current);
    const first = items.find(isActive) ?? null;
    if (!shouldKeepPolling(first, polls)) return;
    timer.current = setTimeout(() => { setPolls((p) => p + 1); reload(); }, POLL_INTERVAL_MS);
    return () => { if (timer.current) clearTimeout(timer.current); };
  }, [items, polls, reload]);

  const trigger = useCallback(async (kind: Job["kind"]) => {
    setBusy(kind); setNotice(null);
    try {
      const body: Record<string, unknown> = { kind };
      if (kind === "crawl" && force) body.force = true;
      const job = await apiFetch<Job>("/admin/jobs", { method: "POST", body: JSON.stringify(body) });
      setNotice({ kind: "ok", text: `${JOB_LABELS[kind].title} queued (job ${job.id.slice(0, 8)}).` });
      setPage(1); setPolls(0); reload();
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) { onUnauthorized(); return; }
      if (err instanceof ApiError && err.status === 409) {
        setNotice({ kind: "err", text: `${JOB_LABELS[kind].title} is already queued or running; wait for it to finish.` });
        setPolls(0); reload();
      } else setNotice({ kind: "err", text: err instanceof Error ? err.message : "Could not start the job." });
    } finally { setBusy(null); }
  }, [force, onUnauthorized, reload]);

  return (
    <>
      <PageHeader title="Jobs" subtitle="Run the crawler or the matching pass on demand. Jobs run in the background workers; one job per kind at a time."
        actions={<button type="button" className="secondary" onClick={() => { setPolls(0); reload(); }}>Refresh</button>} />
      <div className="job-cards">
        {(Object.keys(JOB_LABELS) as Job["kind"][]).map((k) => {
          const active = items.find((j) => j.kind === k && isActive(j));
          return (
            <section key={k} className="panel" aria-labelledby={`jt-${k}`}>
              <h2 id={`jt-${k}`}>{JOB_LABELS[k].title}</h2>
              <p className="hint">{JOB_LABELS[k].description}</p>
              {k === "crawl" ? <label className="check"><input type="checkbox" checked={force} onChange={(e) => setForce(e.target.checked)} /> Crawl sources even if not yet due</label> : null}
              <p><button type="button" disabled={busy !== null || !!active} onClick={() => trigger(k)} data-testid={`run-${k}`}>
                {busy === k ? "Starting…" : active ? `${active.status === "queued" ? "Queued" : "Running"}…` : "Run now"}
              </button></p>
            </section>
          );
        })}
      </div>
      {notice ? <p role={notice.kind === "err" ? "alert" : "status"} className={notice.kind === "err" ? "form-error" : "success-note"}>{notice.text}</p> : null}
      {anyActive && polls >= MAX_POLLS ? <p className="hint" role="status">Automatic updates paused. Use Refresh to check again.</p> : null}

      <h2>History</h2>
      {list.error ? <ErrorState message={list.error} onRetry={list.reload} /> : !list.data ? <Skeleton lines={5} label="Loading jobs" /> : items.length === 0 ? (
        <EmptyState title="No jobs yet">Use “Run now” above to start one.</EmptyState>
      ) : (
        <>
          <div className="table-wrap"><table className="table" data-testid="jobs-table">
            <thead><tr><th>Job</th><th>Status</th><th>Queued</th><th>Duration</th><th>Result</th></tr></thead>
            <tbody>{items.map((j) => (
              <tr key={j.id}>
                <td>{JOB_LABELS[j.kind].title}<br /><span className="hint">{j.id.slice(0, 8)}</span></td>
                <td><span className={`status status-${j.status}`}>{j.status}</span></td>
                <td>{formatDate(j.created_at, true)}</td>
                <td>{j.duration_seconds !== null ? `${j.duration_seconds.toFixed(1)} s` : "—"}</td>
                <td>{j.status === "failed" ? <span className="form-error">{j.error_code}: {j.error_message}</span> : resultSummary(j.result).join(" · ") || "—"}</td>
              </tr>
            ))}</tbody></table></div>
          <Pager page={page} pages={pageCount(list.data.total, SIZE)} label="Job pages" onPage={(p) => { setPage(p); setPolls(0); }} />
        </>
      )}
    </>
  );
}
