// Types and pure helpers for the Phase 15C admin views (signals, research, source health, identity).
// Everything shown is computed by the backend; this module only formats it.

export type EventRow = {
  id: string; brand: string; brand_verification: string; title: string; status: "candidate" | "accepted" | "rejected";
  review_source: string | null; signal_type: string | null; brand_role: string | null; evidence_confidence: string | null;
  decision_reasons: string[] | null; explicit_open_call: boolean; first_seen_at: string; last_seen_at: string;
  audience: string | null; marketing_relevance: string | null; articles: number; leads: number;
};

export type EventEvidence = {
  article_id: string; title: string; url: string; source: string; published_at: string | null; signal_type: string | null;
  signal_subtype: string | null; strength: string | null; brand_role: string | null; method: string | null;
  quote: string | null; quote_field: string | null; reasons: string[] | null;
};

export type EventDetail = EventRow & {
  observed_fact: string | null; relevance_reasons: string[] | null; policy_version: string | null;
  evidence: EventEvidence[]; leads: Record<string, number>;
  decisions: { created_at: string; previous_status: string | null; status: string; reasons: string[] | null; actor: string; policy_version: string | null }[];
};

export type SignalsSummary = {
  pairs: number; classification_queue: number; classification_errors: number; evaluation_queue: number;
  events: Record<string, number>; pending_reasons: Record<string, number>; identity_conflicts: number;
  leads: Record<string, number>; classification_version: string | null; policy: Record<string, unknown>;
  last_cycle: Record<string, unknown> | null;
};

export type ResearchTask = {
  id: string; kind: string; status: string; origin: string; priority: number; brand_name: string | null; event_id: string | null;
  params: Record<string, unknown>; attempts: number; summary: string | null; error: string | null;
  created_at: string; started_at: string | null; finished_at: string | null;
};

export type TraceStep = { tool: string; outcome?: string; query?: string; domain?: string; results?: number; http_status?: number; text_chars?: number };

export type ResearchTaskDetail = ResearchTask & {
  result: Record<string, unknown> & { trace?: TraceStep[]; rejected?: Record<string, number> };
  articles: { id: string; title: string; url: string; published_at: string | null; processing_status: string; linked_brands: number }[];
  agent_run?: Record<string, unknown> | null;
  agent_steps?: { sequence: number; step_type: string; tool_name: string | null; status: string }[];
};

export type ResearchSummary = {
  by_kind_status: Record<string, Record<string, number>>;
  last_plan: Record<string, unknown> | null;
  last_7_days: { succeeded: number; no_finding: number; failed: number; skipped: number; articles_ingested: number };
  demand: { category: string; creators: number; leads_per_creator: number }[];
};

export type SourceHealth = {
  id: string; name: string; source_type: string; origin: string; is_active: boolean; source_url: string;
  last_status: string | null; last_error: string | null; last_http_status: number | null; consecutive_failures: number | null;
  last_attempted_at: string | null; last_successful_at: string | null; rate_limited_until: string | null;
  articles: number; articles_7d: number; full_text: number; full_text_unavailable: number;
  proposed_ingestion: { source_type: string; url: string } | null; fetch_full_text: boolean;
};

export type Duplicate = { brand_a: string; brand_b: string; names: [string, string]; basis: string[]; auto_mergeable: boolean; domain: string | null };

const REASON_LABELS: Record<string, string> = {
  single_source_moderate_signal: "Single source, moderate signal",
  context_signal_needs_corroboration: "Context signal needs corroboration",
  provisional_identity_unconfirmed: "Brand identity not confirmed",
  llm_only_single_source: "Model-only, single source",
  not_creator_marketing_activity: "Not creator-marketing activity",
  brand_not_responsible: "Brand is not the responsible party",
  no_meaningful_signal: "No meaningful signal",
  stale_evidence: "Evidence is stale",
  expired: "Expired",
  brand_inactive: "Brand inactive",
  strong_single_source: "Strong single source",
  corroborated: "Corroborated by independent sources",
};

/** Human label for a decision reason code; unknown / parameterized codes are shown as-is (they are backend data). */
export function reasonLabel(code: string): string {
  if (code.startsWith("suspected_duplicate_brand:")) return `Possible duplicate of ${code.slice(26)}`;
  return REASON_LABELS[code] ?? code.replace(/_/g, " ");
}

export function healthState(s: Pick<SourceHealth, "is_active" | "last_status" | "consecutive_failures" | "rate_limited_until">, now = new Date()): "inactive" | "rate_limited" | "failing" | "ok" | "never" {
  if (!s.is_active) return "inactive";
  if (s.rate_limited_until && new Date(s.rate_limited_until) > now) return "rate_limited";
  if ((s.consecutive_failures ?? 0) > 0 || s.last_status === "failed") return "failing";
  if (!s.last_status) return "never";
  return "ok";
}

export function fullTextShare(s: Pick<SourceHealth, "articles" | "full_text">): string {
  if (!s.articles) return "–";
  return `${Math.round((100 * s.full_text) / s.articles)}%`;
}

export function traceLine(t: TraceStep): string {
  const parts = [t.tool];
  if (t.query) parts.push(`“${t.query}”`);
  if (t.domain) parts.push(t.domain);
  if (t.results !== undefined) parts.push(`${t.results} results`);
  if (t.outcome) parts.push(t.outcome.replace(/_/g, " "));
  if (t.http_status) parts.push(`HTTP ${t.http_status}`);
  return parts.join(" · ");
}

export const RESEARCH_KINDS: Record<string, string> = {
  event_investigation: "Investigate pending event", opportunity_validation: "Validate opportunity",
  brand_enrichment: "Enrich brand", identity_resolution: "Resolve identity", niche_discovery: "Category discovery",
  brand_discovery: "Global discovery", source_discovery: "Source discovery",
};

// Phase 15D: providers as each worker last reported them, creator match queue, research fairness
export type ProviderState = {
  key: string; provider: string; state: "disabled" | "closed" | "degraded" | "open" | "half_open"; configured: boolean;
  consecutive_failures: number; last_error: string | null; retry_in_seconds: number | null; skipped_calls: number;
  probe: { status: string; error?: string } | null; updated_at: string;
};
export type PipelineHealth = {
  providers: ProviderState[];
  matching_requests: { pending: number; running: number; done_24h: number; failed_24h: number; p50_s: number | null; p90_s: number | null };
  research_groups: Record<string, { queued: number; oldest_queued_hours: number; finished_24h: number }>;
  research_served_total: Record<string, number>;
};

/** "research-worker" from "provider:ollama:research-worker". */
export function providerComponent(key: string): string {
  return key.split(":").slice(2).join(":") || "?";
}

export function providerLabel(p: Pick<ProviderState, "state" | "retry_in_seconds" | "probe">): string {
  if (p.state === "disabled") return "disabled (not configured)";
  if (p.state === "open") return p.retry_in_seconds != null ? `unavailable, retry in ${p.retry_in_seconds}s` : "unavailable";
  if (p.state === "half_open") return "trial call allowed";
  if (p.state === "degraded") return "degraded (recent failures)";
  return p.probe?.status && p.probe.status !== "ok" ? `ok (probe: ${p.probe.status})` : "ok";
}
