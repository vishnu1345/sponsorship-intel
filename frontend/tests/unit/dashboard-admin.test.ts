import { describe, expect, it } from "vitest";

import { JOB_LABELS, MAX_POLLS, changedFields, isActive, parseList, resultSummary, shouldKeepPolling } from "@/lib/admin";
import { initials, METRIC_ORDER, pageWindow } from "@/lib/dashboard";

describe("pageWindow", () => {
  it("shows every page when few", () => expect(pageWindow(2, 3)).toEqual([1, 2, 3]));
  it("collapses distant pages with ellipses", () => expect(pageWindow(6, 12)).toEqual([1, "…", 5, 6, 7, "…", 12]));
  it("keeps the first pages near the start", () => expect(pageWindow(1, 12)).toEqual([1, 2, "…", 12]));
});

describe("initials", () => {
  it("uses first and last word", () => expect(initials("Glowleaf Organics Pvt")).toBe("GP"));
  it("handles one word and blanks", () => { expect(initials("zivame")).toBe("Z"); expect(initials("  ")).toBe("?"); });
});

describe("dashboard metrics", () => {
  it("shows exactly the four defined creator metrics", () =>
    expect(METRIC_ORDER.map((m) => m.key)).toEqual(["new_this_week", "high_scoring", "brands_contacted", "deals_secured"]));
  it("labels reported deals as creator-reported", () => expect(METRIC_ORDER[3].label).toMatch(/reported/i));
});

describe("job polling", () => {
  const job = (status: "queued" | "running" | "succeeded" | "failed") => ({ status });
  it("polls only active jobs", () => {
    expect(shouldKeepPolling(job("queued"), 0)).toBe(true);
    expect(shouldKeepPolling(job("running"), 3)).toBe(true);
    expect(shouldKeepPolling(job("succeeded"), 0)).toBe(false);
    expect(shouldKeepPolling(job("failed"), 0)).toBe(false);
    expect(shouldKeepPolling(null, 0)).toBe(false);
  });
  it("is bounded", () => expect(shouldKeepPolling(job("running"), MAX_POLLS)).toBe(false));
  it("knows active states", () => { expect(isActive(job("queued"))).toBe(true); expect(isActive(job("failed"))).toBe(false); });
  it("labels every job kind the backend accepts", () => expect(Object.keys(JOB_LABELS).sort()).toEqual(
    ["brand_discovery", "content_fetch", "crawl", "event_signals", "rescore", "research_plan"]));
});

describe("admin form helpers", () => {
  it("summarises only scalar results", () =>
    expect(resultSummary({ sources_crawled: 2, by_status: { ok: 1 }, status: "completed" })).toEqual(["sources crawled: 2", "status: completed"]));
  it("diffs only changed fields", () =>
    expect(changedFields({ a: 1, b: ["x"], c: null }, { a: 1, b: ["x", "y"], c: null })).toEqual({ b: ["x", "y"] }));
  it("parses comma lists without duplicates", () => expect(parseList(" a, b ,a,\n c,, ")).toEqual(["a", "b", "c"]));
});
