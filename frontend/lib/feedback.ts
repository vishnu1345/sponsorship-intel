// Types and pure helpers for creator feedback and opportunity outcomes (Phase 13). Text is rendered as text by React.

export type Current = {
  value: string | null;
  label: string;
  reasons: string[];
  note: string | null;
  source: "creator_reported" | "platform_verified";
  source_label: string;
  created_at: string | null;
};

export type HistoryRow = Current & {
  id: string;
  kind: "relevance" | "outcome";
  recommendation_at_the_time: { score: number | null; tier: string | null; scoring_version: string | null; crm_stage: string | null } | null;
};

export type FeedbackView = {
  lead_id: string;
  relevance: Current | null;
  outcome: Current | null;
  history: HistoryRow[];
  prompt: { kind: string; text: string; suggested_outcome: string | null } | null;
  options: {
    relevance: { value: string; label: string }[];
    outcomes: { value: string; label: string; hint: string | null; allows_reasons: boolean }[];
    reasons: { value: string; label: string }[];
    max_reasons: number;
    note_max: number;
  };
  privacy_note: string;
  recorded?: boolean;
};

/** Reasons only make sense for a negative relevance value, or an outcome that allows them. */
export function reasonsAllowed(kind: "relevance" | "outcome", value: string, view: FeedbackView): boolean {
  if (!value) return false;
  if (kind === "relevance") return value !== "relevant";
  return view.options.outcomes.find((o) => o.value === value)?.allows_reasons ?? false;
}

export function toggleReason(selected: string[], reason: string, max: number): string[] {
  if (selected.includes(reason)) return selected.filter((r) => r !== reason);
  return selected.length >= max ? selected : [...selected, reason];
}

export function sameDetails(a: { value: string; reasons: string[]; note: string }, cur: Current | null): boolean {
  if (!cur) return !a.value;
  return a.value === (cur.value ?? "") && a.note.trim() === (cur.note ?? "") &&
    [...a.reasons].sort().join() === [...cur.reasons].sort().join();
}
