// Types and pure helpers for the creator dashboard and relationship view (Phase 14).
import type { CrmStage, LeadSummary } from "@/lib/leads";

export type Notice = { id: string; kind: string; title: string; body: string; digest_id: string; created_at: string; read_at: string | null };

export type DashboardData = {
  metrics: { new_this_week: number; high_scoring: number; brands_contacted: number; deals_secured: number; unread: number };
  definitions: Record<string, string>;
  high_score_threshold: number;
  top_opportunities: LeadSummary[];
  recent_notifications: Notice[];
  unread_notifications: number;
  crm: {
    by_stage: Record<string, number>;
    stage_labels: Record<string, string>;
    follow_up_days: number;
    follow_ups: { brand: string; stage: CrmStage; stage_label: string; last_contacted_at: string; days_since: number; lead_id: string | null }[];
  };
};

export type Relationship = {
  relationship_id: string;
  brand: { id: string; name: string; logo_url: string | null };
  stage: CrmStage;
  stage_label: string;
  first_contacted_at: string | null;
  last_contacted_at: string | null;
  updated_at: string;
  opportunity_count: number;
  best_lead_id: string | null;
  outcomes: string[];
  note_count: number;
};

export type RelationshipPage = { items: Relationship[]; total: number; page: number; page_size: number; stage_labels: Record<string, string>; note: string };

export const METRIC_ORDER: { key: keyof DashboardData["metrics"]; label: string }[] = [
  { key: "new_this_week", label: "New this week" },
  { key: "high_scoring", label: "High-scoring" },
  { key: "brands_contacted", label: "Brands contacted" },
  { key: "deals_secured", label: "Deals secured (reported)" },
];

/** Page numbers to show around the current page, e.g. [1, "…", 4, 5, 6, "…", 12]. */
export function pageWindow(current: number, total: number, radius = 1): (number | "…")[] {
  const out: (number | "…")[] = [];
  for (let p = 1; p <= total; p++) {
    if (p === 1 || p === total || Math.abs(p - current) <= radius) out.push(p);
    else if (out[out.length - 1] !== "…") out.push("…");
  }
  return out;
}

export function initials(name: string): string {
  const parts = name.trim().split(/\s+/).filter(Boolean);
  return ((parts[0]?.[0] ?? "?") + (parts.length > 1 ? parts[parts.length - 1][0] : "")).toUpperCase();
}
