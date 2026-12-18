import { describe, expect, it } from "vitest";

import {
  rationaleLines,
  type Rationale,
  CRM_STAGES,
  DEFAULT_FILTERS,
  KIND_INFO,
  conciseReason,
  contactHref,
  formatScore,
  leadsQuery,
  pageCount,
  referenceDateText,
  safeExternalUrl,
  signalLabel,
  stageLabel,
  selectionText,
} from "@/lib/leads";

describe("score display", () => {
  it("shows the backend score with one decimal and never as a percentage", () => {
    expect(formatScore(93.7)).toBe("93.7");
    expect(formatScore(64.3249)).toBe("64.3");
    expect(formatScore(70)).toBe("70.0");
    expect(formatScore(null)).toBe("—");
    expect(formatScore(Number.NaN)).toBe("—");
    expect(formatScore(55)).not.toContain("%");
  });
});

describe("dates", () => {
  it("distinguishes a known event date from fallback dates", () => {
    expect(referenceDateText({ reference_date: "2026-12-10T00:00:00+00:00", date_kind: "event_date", age_days: 0, upcoming: false }).known).toBe(true);
    const pub = referenceDateText({ reference_date: "2026-12-10T00:00:00+00:00", date_kind: "first_published", age_days: 2, upcoming: false });
    expect(pub.known).toBe(false);
    expect(pub.text).toMatch(/First published .* \(no event date known\)/);
    expect(referenceDateText({ reference_date: "2026-12-10", date_kind: "first_observed", age_days: 2, upcoming: false }).text)
      .toMatch(/First observed/);
    expect(referenceDateText({ reference_date: "2026-12-30", date_kind: "event_date", age_days: 0, upcoming: true }).text).toMatch(/upcoming/);
    expect(referenceDateText({ reference_date: null, date_kind: null, age_days: null, upcoming: null }).text).toBe("Date unknown");
  });
});

describe("safe external URLs", () => {
  it("allows only http(s)", () => {
    expect(safeExternalUrl("https://brand.example.com/x")).toBe("https://brand.example.com/x");
    expect(safeExternalUrl("http://brand.example.com")).toBe("http://brand.example.com/");
    expect(safeExternalUrl("javascript:alert(1)")).toBeNull();
    expect(safeExternalUrl("data:text/html,<b>x</b>")).toBeNull();
    expect(safeExternalUrl("not a url")).toBeNull();
    expect(safeExternalUrl(null)).toBeNull();
  });
  it("never turns an email into a link (copy only)", () => {
    expect(contactHref({ contact_type: "email", contact_value: "a@brand.example.com" })).toBeNull();
    expect(contactHref({ contact_type: "contact_form", contact_value: "https://brand.example.com/contact" }))
      .toBe("https://brand.example.com/contact");
    expect(contactHref({ contact_type: "other_url", contact_value: "javascript:alert(1)" })).toBeNull();
  });
});

describe("lead list query", () => {
  it("builds bounded query strings from filters", () => {
    expect(leadsQuery(DEFAULT_FILTERS)).toBe("/creators/me/leads?page=1&page_size=10&status=open&sort=score");
    const q = leadsQuery({ page: 0, status: "all", signal_type: "product_launch", crm_stage: "contacted", sort: "recent", q: " glow ", unread: true });
    expect(q).toContain("page=1");
    expect(q).toContain("signal_type=product_launch");
    expect(q).toContain("crm_stage=contacted");
    expect(q).toContain("sort=recent");
    expect(q).toContain("q=glow");
    expect(q).toContain("unread=true");
    expect(q).not.toContain("creator_id");
  });
  it("counts pages", () => {
    expect(pageCount(0)).toBe(1);
    expect(pageCount(10)).toBe(1);
    expect(pageCount(11)).toBe(2);
  });
});

describe("vocabularies", () => {
  it("has the seven documented CRM stages in order", () => {
    expect(CRM_STAGES.map((s) => s.value)).toEqual(
      ["new", "researching", "contacted", "awaiting_reply", "interested", "not_interested", "closed"]);
    expect(stageLabel("awaiting_reply")).toBe("Awaiting reply");
  });
  it("labels signals and the three opportunity kinds", () => {
    expect(signalLabel("public_creator_recruitment")).toBe("Public creator recruitment");
    expect(signalLabel("unknown_thing")).toBe("unknown thing");
    expect(signalLabel(null)).toBe("Unclassified");
    expect(Object.keys(KIND_INFO).sort()).toEqual(["brand_intelligence", "explicit_collaboration", "open_call", "potential"]);
    expect(KIND_INFO.open_call.description).toMatch(/not confirmed by a reviewer/);
    expect(KIND_INFO.potential.description).toMatch(/inferred, not confirmed/);
  });
  it("picks a non-caveat reason for cards", () => {
    expect(conciseReason([{ kind: "caveat", text: "c" }, { kind: "observed_fact", text: "f" },
      { kind: "inferred_relevance", text: "r" }])).toBe("r");
    expect(conciseReason([{ kind: "caveat", text: "c" }])).toBeNull();
  });
});

describe("selectionText", () => {
  it("separates automatic selection from human review and never implies a probability", () => {
    expect(selectionText(undefined)).toBe("Not recorded");
    expect(selectionText({ observed_fact: null, open_call_observed: false, selection: "automatic", evidence_confidence: "high" }))
      .toBe("Selected automatically by a versioned evidence policy (evidence confidence: high); not reviewed by a person");
    expect(selectionText({ observed_fact: null, open_call_observed: false, selection: "reviewer", evidence_confidence: null }))
      .toBe("Reviewed by a person");
  });
});

describe("rationaleLines (Phase 15D)", () => {
  const base: Rationale = {
    version: "r1", scoring_version: "m15.3", eligible: true, basis: "corroborated_industry_fit",
    supporting: [
      { feature: "semantic", met: false, value: 41.2, threshold: 45 },
      { feature: "category", met: true, creator_category: "beauty", brand_industry: "beauty_personal_care",
        mapping_weight: 1, threshold: 0.8, industry_inferred: true, context_agrees: true },
    ],
    event: { signal_type: "influencer_campaign", audience: "consumer", marketing_relevance: "direct", review_source: "auto_policy" },
    audience_fit: { business_event: false, creator_serves_business: false, matched_terms: [] },
    exclusions: [],
  };
  it("states each used input with its value and threshold", () => {
    const lines = rationaleLines(base);
    expect(lines[0]).toBe("Semantic similarity 41.2 (needs 45 to count as specific fit): not met.");
    expect(lines[1]).toContain("inferred, confirmed by the event text");
    expect(lines[1]).toContain("met.");
  });
  it("explains business-audience fit only for business events", () => {
    const lines = rationaleLines({ ...base, audience_fit: { business_event: true, creator_serves_business: false, matched_terms: [] } });
    expect(lines.at(-1)).toBe("Business-audience activity; your profile does not mention a business audience.");
  });
  it("reports a missing embedding instead of a number", () => {
    const lines = rationaleLines({ ...base, supporting: [{ feature: "semantic", met: false, available: false }] });
    expect(lines).toEqual(["Semantic similarity: not available (no compatible profile embedding yet)."]);
  });
});
