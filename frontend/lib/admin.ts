// Types and pure helpers for the administrator console (Phase 14). All authority is enforced by the backend.

export type Job = {
  id: string;
  kind: "crawl" | "rescore" | "brand_discovery" | "event_signals" | "content_fetch" | "research_plan";
  status: "queued" | "running" | "succeeded" | "failed";
  params: Record<string, unknown>;
  result: Record<string, unknown> | null;
  error_code: string | null;
  error_message: string | null;
  created_at: string;
  started_at: string | null;
  finished_at: string | null;
  duration_seconds: number | null;
};

export type Paged<T> = { items: T[]; total: number; page: number; page_size: number };

export const JOB_LABELS: Record<Job["kind"], { title: string; description: string }> = {
  crawl: { title: "Crawl RSS sources", description: "Runs one crawl cycle over the sources that are due. Respects robots.txt and per-source limits." },
  rescore: { title: "Re-score opportunities", description: "Runs one full matching pass for all creators and updates their ranked opportunities." },
  brand_discovery: { title: "Brand discovery", description: "Evaluates new brand candidates from recent articles (also runs automatically)." },
  event_signals: { title: "Event signals", description: "Classifies new articles and re-evaluates event eligibility (also runs automatically)." },
  content_fetch: { title: "Fetch article text", description: "Retrieves full text for recent articles where the publisher allows it (also runs after every crawl)." },
  research_plan: { title: "Plan research", description: "Plans research tasks now from pending events, brand gaps and creator demand (also runs hourly)." },
};

export const isActive = (j: Pick<Job, "status">) => j.status === "queued" || j.status === "running";

// Bounded status checking: poll every few seconds, give up after a fixed number of checks (the user can refresh by hand).
export const POLL_INTERVAL_MS = 3000;
export const MAX_POLLS = 60;

export function shouldKeepPolling(job: Pick<Job, "status"> | null, polls: number): boolean {
  return !!job && isActive(job) && polls < MAX_POLLS;
}

/** Compact "key: value" summary of a result object (counts only), for display. */
export function resultSummary(result: Record<string, unknown> | null): string[] {
  if (!result) return [];
  return Object.entries(result)
    .filter(([, v]) => typeof v === "number" || typeof v === "boolean" || typeof v === "string")
    .map(([k, v]) => `${k.replace(/_/g, " ")}: ${String(v)}`);
}

export const SOURCE_TYPES = ["rss", "news_website", "brand_website", "sitemap", "press_release", "public_api"] as const;

/** Only the fields that differ, for a PATCH. */
export function changedFields<T extends Record<string, unknown>>(before: T, after: T): Partial<T> {
  const out: Partial<T> = {};
  for (const k of Object.keys(after) as (keyof T)[]) {
    if (JSON.stringify(before[k]) !== JSON.stringify(after[k])) out[k] = after[k];
  }
  return out;
}

/** Comma/newline separated text to a trimmed, de-duplicated list. */
export function parseList(text: string): string[] {
  return [...new Set(text.split(/[,\n]/).map((s) => s.trim()).filter(Boolean))];
}
