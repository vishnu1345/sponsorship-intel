import { describe, expect, it } from "vitest";

import { reasonsAllowed, sameDetails, toggleReason, type Current, type FeedbackView } from "@/lib/feedback";

const view = { options: { outcomes: [{ value: "deal_secured", allows_reasons: false }, { value: "brand_declined", allows_reasons: true }] } } as unknown as FeedbackView;
const cur = { value: "brand_declined", reasons: ["other", "niche_mismatch"], note: "n" } as Current;

describe("feedback helpers", () => {
  it("allows reasons only where they apply", () => {
    expect(reasonsAllowed("relevance", "relevant", view)).toBe(false);
    expect(reasonsAllowed("relevance", "not_relevant", view)).toBe(true);
    expect(reasonsAllowed("relevance", "", view)).toBe(false);
    expect(reasonsAllowed("outcome", "deal_secured", view)).toBe(false);
    expect(reasonsAllowed("outcome", "brand_declined", view)).toBe(true);
  });
  it("toggles reasons within the maximum", () => {
    expect(toggleReason([], "a", 2)).toEqual(["a"]);
    expect(toggleReason(["a"], "a", 2)).toEqual([]);
    expect(toggleReason(["a", "b"], "c", 2)).toEqual(["a", "b"]);
  });
  it("detects unchanged details regardless of reason order", () => {
    expect(sameDetails({ value: "brand_declined", reasons: ["niche_mismatch", "other"], note: " n " }, cur)).toBe(true);
    expect(sameDetails({ value: "brand_declined", reasons: ["other"], note: "n" }, cur)).toBe(false);
    expect(sameDetails({ value: "", reasons: [], note: "" }, null)).toBe(true);
    expect(sameDetails({ value: "x", reasons: [], note: "" }, null)).toBe(false);
  });
});
