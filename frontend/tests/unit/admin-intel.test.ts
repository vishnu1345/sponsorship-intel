import { describe, expect, it } from "vitest";

import { fullTextShare, healthState, providerComponent, providerLabel, reasonLabel, traceLine } from "@/lib/admin-intel";

describe("admin intel helpers", () => {
  it("labels reasons and keeps unknown codes readable", () => {
    expect(reasonLabel("not_creator_marketing_activity")).toBe("Not creator-marketing activity");
    expect(reasonLabel("suspected_duplicate_brand:Hungama")).toBe("Possible duplicate of Hungama");
    expect(reasonLabel("operational:repair")).toBe("operational:repair");
  });

  it("derives source health", () => {
    const now = new Date("2026-12-18T12:00:00Z");
    expect(healthState({ is_active: false, last_status: "succeeded", consecutive_failures: 0, rate_limited_until: null }, now)).toBe("inactive");
    expect(healthState({ is_active: true, last_status: "failed", consecutive_failures: 0, rate_limited_until: "2026-12-18T13:00:00Z" }, now)).toBe("rate_limited");
    expect(healthState({ is_active: true, last_status: "failed", consecutive_failures: 2, rate_limited_until: null }, now)).toBe("failing");
    expect(healthState({ is_active: true, last_status: null, consecutive_failures: 0, rate_limited_until: null }, now)).toBe("never");
    expect(healthState({ is_active: true, last_status: "succeeded", consecutive_failures: 0, rate_limited_until: "2026-12-18T11:00:00Z" }, now)).toBe("ok");
  });

  it("formats coverage and traces", () => {
    expect(fullTextShare({ articles: 0, full_text: 0 })).toBe("–");
    expect(fullTextShare({ articles: 8, full_text: 2 })).toBe("25%");
    expect(traceLine({ tool: "search", query: "x brand", results: 6 })).toBe("search · “x brand” · 6 results");
    expect(traceLine({ tool: "fetch", domain: "example.com", outcome: "robots_disallowed" })).toBe("fetch · example.com · robots disallowed");
  });
});

describe("provider labels (Phase 15D)", () => {
  it("names the worker and explains each gate state", () => {
    expect(providerComponent("provider:ollama:research-worker")).toBe("research-worker");
    expect(providerLabel({ state: "open", retry_in_seconds: 42, probe: null })).toBe("unavailable, retry in 42s");
    expect(providerLabel({ state: "disabled", retry_in_seconds: null, probe: null })).toBe("disabled (not configured)");
    expect(providerLabel({ state: "closed", retry_in_seconds: null, probe: { status: "model_missing" } })).toBe("ok (probe: model_missing)");
  });
});
