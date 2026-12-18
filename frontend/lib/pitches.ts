// Types and pure helpers for pitch drafts (Phase 12). Text from the API is rendered as text by React.

export type Grounding = {
  event_title: string;
  sponsorship_confirmed: boolean;
  evidence: { source: string | null; title: string | null; url: string; published_at: string | null }[];
  contact_department: { key: string; label: string } | null;
  missing: string[];
  dropped_untrusted_items: number;
};

export type Draft = {
  id: string;
  lead_id: string;
  has_draft: boolean;
  subject: string | null;
  body: string | null;
  generation_status: "generating" | "succeeded" | "failed";
  generation_method: "llm" | "template" | null;
  method_label: string | null;
  provider: string | null;
  model: string | null;
  prompt_version: string | null;
  fallback_reason: string | null;
  fallback_message: string | null;
  error_code: string | null;
  error_message: string | null;
  draft_kept: boolean;
  revision: number;
  creator_edited: boolean;
  generated_at: string | null;
  edited_at: string | null;
  updated_at: string;
  grounding: Grounding | null;
  review_note: string;
};

export type DraftResponse = { draft: Draft | null; ai_drafting: boolean; review_note: string };

export const MISSING_LABELS: Record<string, string> = {
  evidence: "supporting article evidence",
  event_description: "event description",
  brand_description: "brand description",
  creator_description: "your content description",
  contact_department: "a suitable contact department",
  alignment_reason: "a documented alignment reason",
};

export function missingSummary(missing: string[]): string | null {
  const labels = missing.map((m) => MISSING_LABELS[m]).filter(Boolean);
  return labels.length ? `Not available to the draft: ${labels.join(", ")}.` : null;
}

/** Subject and body as one plain-text block for the clipboard. */
export function clipboardText(subject: string, body: string): string {
  return `Subject: ${subject}\n\n${body}`;
}

export function isDirty(draft: Draft, subject: string, body: string): boolean {
  return subject !== (draft.subject ?? "") || body !== (draft.body ?? "");
}

/** Replacing text the creator has edited, or has unsaved changes to, needs an explicit confirmation. */
export function needsReplaceConfirmation(draft: Draft | null, dirty: boolean): boolean {
  return !!draft && draft.has_draft && (draft.creator_edited || dirty);
}
