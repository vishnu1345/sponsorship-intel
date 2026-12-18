// Types mirroring the backend lead / CRM / contact responses (app/routers/leads.py, app/routers/contacts.py),
// plus pure presentation helpers. Scores are rendered exactly as the backend computed them: nothing here
// recalculates or converts them into probabilities.

export type OpportunityKind = "explicit_collaboration" | "open_call" | "potential" | "brand_intelligence";
export type LeadStatus = "active" | "saved" | "dismissed" | "expired" | "withdrawn";
export type CrmStage = "new" | "researching" | "contacted" | "awaiting_reply" | "interested" | "not_interested" | "closed";
export type Explanation = { kind: "observed_fact" | "inferred_relevance" | "timing" | "caveat"; text: string };
export type Term = { key: string; label: string };

export type CrmState = {
  stage: CrmStage;
  stage_label: string;
  relationship_id: string | null;
  first_contacted_at: string | null;
  last_contacted_at: string | null;
  contact_source: "creator_reported" | null;
  updated_at: string | null;
  related_leads?: { id: string; title: string; status: LeadStatus }[];
};

export type LeadSummary = {
  id: string;
  brand: { id: string; name: string; website: string | null; logo_url: string | null };
  event: {
    id: string;
    title: string;
    description: string | null;
    signal_type: string | null;
    event_date: string | null;
    expires_at: string | null;
  };
  score: number;
  tier: "high" | "medium" | "low";
  scores: { intent: number; compatibility: number; freshness: number };
  freshness: { reference_date: string | null; date_kind: "event_date" | "first_published" | "first_observed" | null;
    age_days: number | null; upcoming: boolean | null };
  eligible: boolean | null;
  opportunity_kind: OpportunityKind;
  crm: CrmState;
  sponsorship_confirmed: boolean;
  sponsorship_note: string;
  /** How the opportunity was established (Phase 15B); separate from the ranking score. */
  basis?: {
    observed_fact: string | null;
    open_call_observed: boolean;
    selection: "reviewer" | "automatic" | null;
    evidence_confidence: "high" | "medium" | "low" | null;
  };
  reasons: Explanation[];
  status: LeadStatus;
  read: boolean;
  relevance_feedback: "relevant" | "not_relevant" | "unsure" | null;
  notification_eligible: boolean;
  first_matched_at: string;
  last_scored_at: string;
  scoring_version: string;
  score_note: string;
};

export type EvidenceItem = {
  type: string;
  url: string;
  title: string | null;
  source: string | null;
  published_at: string | null;
  retrieved_at: string | null;
  summary: string | null;
  verified_excerpt: string | null;
  supports_claim: string | null;
  representative: boolean;
};

type Feature = Record<string, unknown> & { value?: number | null };
export type ScoreBreakdown = {
  scoring_version: string;
  formula: string;
  final: { score: number; tier: string; eligible: boolean; reasons: string[] };
  contributions: { intent: number; compatibility: number; freshness: number };
  intent: { score: number; base: number; signal_type: string; adjustments: { code: string; points: number; detail: string }[] };
  compatibility: {
    score?: number;
    features: { category?: Feature; semantic?: Feature; niche_keyword?: Feature };
    available?: string[];
    missing?: string[];
  };
  freshness: { score: number; reference_date: string | null; date_kind: string | null; age_days: number | null;
    half_life_days: number | null; upcoming?: boolean; expired?: boolean };
  explanations: Explanation[];
  note?: string;
};

export type LeadDetail = LeadSummary & {
  brand: LeadSummary["brand"] & {
    description: string | null;
    country_code: string | null;
    industries: Term[];
    business_models: Term[];
    niches: { id: string; slug: string; name: string }[];
  };
  event: LeadSummary["event"] & {
    status: string;
    event_date_source: "reviewer" | "discovery_evidence" | null;
    first_seen_at: string;
    first_published_at: string | null;
    collaboration_confirmed: boolean;
    has_unresolved_information: boolean;
    min_audience_size: number | null;
  };
  score_breakdown: ScoreBreakdown;
  evidence: EvidenceItem[];
  last_notified_at: string | null;
  rationale?: Rationale | null;
};

// Phase 15D: structured, versioned basis of the recommendation (from the actual scoring inputs)
export type RationaleSupport = {
  feature: "semantic" | "category" | "niche_keyword";
  met: boolean;
  available?: boolean;
  value?: number;
  threshold?: number;
  creator_category?: string;
  brand_industry?: string;
  mapping_weight?: number;
  industry_source?: string;
  industry_inferred?: boolean;
  context_agrees?: boolean;
  exact_niches?: string[];
  related_niches?: string[];
  matched_keywords?: string[];
};
export type Rationale = {
  version: string;
  scoring_version: string;
  eligible: boolean;
  basis: "niche_or_keyword" | "semantic_relevance" | "curated_industry_fit" | "corroborated_industry_fit" | null;
  supporting: RationaleSupport[];
  event: { signal_type: string | null; audience: string | null; marketing_relevance: string | null; review_source: string | null };
  audience_fit: { business_event: boolean; creator_serves_business: boolean; matched_terms: string[] };
  exclusions: { code: string; label: string }[];
};

export const RATIONALE_BASIS: Record<NonNullable<Rationale["basis"]>, string> = {
  niche_or_keyword: "Your selected niches or keywords appear in this opportunity.",
  semantic_relevance: "The brand and event text is similar to your profile description.",
  curated_industry_fit: "Your category maps strongly to the brand's reviewed industry.",
  corroborated_industry_fit: "Your category maps strongly to the brand's industry, and the event text independently indicates the same industry.",
};

const label = (s?: string | null) => (s ?? "").replace(/_/g, " ");

/** One plain sentence per scoring input that was actually used, with its value and threshold (no invented text). */
export function rationaleLines(r: Rationale): string[] {
  const out: string[] = [];
  for (const s of r.supporting) {
    if (s.feature === "semantic") {
      out.push(s.available === false
        ? "Semantic similarity: not available (no compatible profile embedding yet)."
        : `Semantic similarity ${s.value} (needs ${s.threshold} to count as specific fit): ${s.met ? "met" : "not met"}.`);
    } else if (s.feature === "category") {
      const source = s.industry_inferred ? (s.context_agrees ? "inferred, confirmed by the event text" : "inferred") : "reviewed";
      out.push(`Category: your ${label(s.creator_category)} → brand ${label(s.brand_industry)} (${source}), mapping weight ${s.mapping_weight} (needs ${s.threshold}): ${s.met ? "met" : "not met"}.`);
    } else if (s.feature === "niche_keyword") {
      const parts = [...(s.exact_niches ?? []), ...(s.related_niches ?? []), ...(s.matched_keywords ?? [])];
      out.push(parts.length ? `Niches / keywords matched: ${parts.join(", ")}.` : "No niche or keyword match.");
    }
  }
  if (r.audience_fit.business_event) {
    out.push(r.audience_fit.creator_serves_business
      ? `Business-audience activity; your profile addresses businesses (${r.audience_fit.matched_terms.join(", ")}).`
      : "Business-audience activity; your profile does not mention a business audience.");
  }
  return out;
}

export type LeadPage = { items: LeadSummary[]; total: number; page: number; page_size: number };

export type HistoryEntry = {
  id: string;
  previous_stage: CrmStage | null;
  new_stage: CrmStage;
  new_stage_label: string;
  actor: "creator";
  change_source: "manual";
  reason: string | null;
  lead_id: string | null;
  created_at: string;
};
export type StageUpdate = { crm: CrmState; changed: boolean; history_entry: HistoryEntry | null; shared_with_leads: number };
export type CrmNote = { id: string; content: string; lead_id: string | null; created_at: string; updated_at: string };

export type BrandContact = {
  id: string;
  contact_type: "email" | "contact_form" | "partnership_page" | "instagram" | "linkedin" | "other_url";
  contact_type_label: string;
  contact_value: string;
  department: string;
  department_label: string;
  contact_name: string | null;
  job_title: string | null;
  description: string | null;
  source_url: string | null;
  source_kind: string | null;
  source_kind_label: string | null;
  verification_status: "unverified" | "source_verified" | "stale";
  verification_label: string;
  last_verified_at: string | null;
  needs_reverification: boolean;
  suitability: { rank: number; tier: number; label: string; explanation: string };
};
export type ContactList = { brand_id: string; items: BrandContact[]; total_available: number; note: string };

// ------------------------------------------------------------------------------------------ vocabularies
export const CRM_STAGES: { value: CrmStage; label: string; description: string }[] = [
  { value: "new", label: "New", description: "No action recorded yet." },
  { value: "researching", label: "Researching", description: "You are researching this brand." },
  { value: "contacted", label: "Contacted", description: "You reached out (recorded by you; the platform sent nothing)." },
  { value: "awaiting_reply", label: "Awaiting reply", description: "You are waiting for the brand to reply." },
  { value: "interested", label: "Interested", description: "The brand told you it is interested." },
  { value: "not_interested", label: "Not interested", description: "The brand declined, or you decided against it." },
  { value: "closed", label: "Closed", description: "Closed for now; can be reopened." },
];

export const SIGNAL_LABELS: Record<string, string> = {
  public_creator_recruitment: "Public creator recruitment",
  explicit_collaboration_invitation: "Collaboration invitation",
  influencer_campaign: "Influencer campaign",
  marketing_campaign: "Marketing campaign",
  product_launch: "Product launch",
  seasonal_promotion: "Seasonal promotion",
  brand_partnership: "Brand partnership",
  market_expansion: "Market expansion",
  funding_announcement: "Funding announcement",
  general_brand_news: "General brand news",
  other: "Other",
};

export const KIND_INFO: Record<OpportunityKind, { label: string; description: string }> = {
  explicit_collaboration: {
    label: "Explicit collaboration",
    description: "A reviewer confirmed from the evidence that the brand is looking for creator collaborations.",
  },
  open_call: {
    label: "Open call",
    description: "The source publicly invites creators to take part. Detected automatically from the quoted text; " +
      "not confirmed by a reviewer.",
  },
  potential: {
    label: "Potential opportunity",
    description: "A marketing signal that may involve creators. Creator collaboration is inferred, not confirmed.",
  },
  brand_intelligence: {
    label: "Brand intelligence",
    description: "General business news about the brand. Useful context; not a creator sponsorship signal.",
  },
};

/** Plain-language account of how an event was selected; the evidence confidence is not a probability. */
export function selectionText(basis: LeadSummary["basis"]): string {
  if (!basis || basis.selection === null) return "Not recorded";
  const conf = basis.evidence_confidence ? ` (evidence confidence: ${basis.evidence_confidence})` : "";
  return basis.selection === "reviewer"
    ? `Reviewed by a person${conf}`
    : `Selected automatically by a versioned evidence policy${conf}; not reviewed by a person`;
}

export const STATUS_LABELS: Record<LeadStatus, string> = {
  active: "Active", saved: "Saved", dismissed: "Dismissed", expired: "Expired", withdrawn: "No longer recommended",
};

export function signalLabel(signal: string | null): string {
  return signal ? SIGNAL_LABELS[signal] ?? signal.replace(/_/g, " ") : "Unclassified";
}

export function stageLabel(stage: CrmStage): string {
  return CRM_STAGES.find((s) => s.value === stage)?.label ?? stage;
}

/** Ranking score as the backend computed it, never as a percentage. */
export function formatScore(score: number | null | undefined): string {
  if (score === null || score === undefined || Number.isNaN(score)) return "—";
  return (Math.round(score * 10) / 10).toFixed(1);
}

export function formatDate(iso: string | null | undefined, withTime = false): string {
  if (!iso) return "Unknown";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return "Unknown";
  return withTime
    ? d.toLocaleString("en-IN", { dateStyle: "medium", timeStyle: "short" })
    : d.toLocaleDateString("en-IN", { dateStyle: "medium" });
}

/** Which date the opportunity is dated by, and whether it is a known event date or a fallback. */
export function referenceDateText(f: LeadSummary["freshness"]): { text: string; known: boolean } {
  if (!f.reference_date || !f.date_kind) return { text: "Date unknown", known: false };
  const d = formatDate(f.reference_date);
  switch (f.date_kind) {
    case "event_date":
      return { text: f.upcoming ? `Event date ${d} (upcoming)` : `Event date ${d}`, known: true };
    case "first_published":
      return { text: `First published ${d} (no event date known)`, known: false };
    default:
      return { text: `First observed ${d} (no publication date known)`, known: false };
  }
}

/** Only http(s) URLs are rendered as links; anything else is shown as text. */
export function safeExternalUrl(raw: string | null | undefined): string | null {
  if (!raw) return null;
  try {
    const u = new URL(raw);
    return u.protocol === "https:" || u.protocol === "http:" ? u.toString() : null;
  } catch {
    return null;
  }
}

export type LeadFilters = {
  page: number;
  status: "open" | "all" | LeadStatus;
  signal_type: string;
  crm_stage: "" | CrmStage;
  sort: "score" | "recent" | "freshness" | "intent";
  q: string;
  unread: boolean;
};

export const DEFAULT_FILTERS: LeadFilters = { page: 1, status: "open", signal_type: "", crm_stage: "", sort: "score", q: "", unread: false };
export const PAGE_SIZE = 10;

export function leadsQuery(f: LeadFilters): string {
  const p = new URLSearchParams({ page: String(Math.max(1, f.page)), page_size: String(PAGE_SIZE), status: f.status,
    sort: f.sort });
  if (f.signal_type) p.set("signal_type", f.signal_type);
  if (f.crm_stage) p.set("crm_stage", f.crm_stage);
  if (f.q.trim()) p.set("q", f.q.trim());
  if (f.unread) p.set("unread", "true");
  return `/creators/me/leads?${p.toString()}`;
}

export function pageCount(total: number, pageSize = PAGE_SIZE): number {
  return Math.max(1, Math.ceil(total / pageSize));
}

/** First explanation that is not a caveat: the one-line "why" on a card. */
export function conciseReason(reasons: Explanation[]): string | null {
  return (reasons.find((r) => r.kind === "inferred_relevance") ?? reasons.find((r) => r.kind !== "caveat"))?.text ?? null;
}

export function contactHref(c: Pick<BrandContact, "contact_type" | "contact_value">): string | null {
  return c.contact_type === "email" ? null : safeExternalUrl(c.contact_value);
}
