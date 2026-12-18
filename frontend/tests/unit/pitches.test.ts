import { describe, expect, it } from "vitest";

import { clipboardText, isDirty, missingSummary, needsReplaceConfirmation, type Draft } from "@/lib/pitches";

const base = { has_draft: true, subject: "S", body: "B", creator_edited: false } as Draft;

describe("pitch helpers", () => {
  it("formats clipboard text", () => expect(clipboardText("Hi", "Body")).toBe("Subject: Hi\n\nBody"));
  it("detects unsaved changes", () => {
    expect(isDirty(base, "S", "B")).toBe(false);
    expect(isDirty(base, "S2", "B")).toBe(true);
  });
  it("requires confirmation only when replacing edited or dirty text", () => {
    expect(needsReplaceConfirmation(null, false)).toBe(false);
    expect(needsReplaceConfirmation(base, false)).toBe(false);
    expect(needsReplaceConfirmation({ ...base, creator_edited: true }, false)).toBe(true);
    expect(needsReplaceConfirmation(base, true)).toBe(true);
  });
  it("summarizes missing facts", () => {
    expect(missingSummary([])).toBeNull();
    expect(missingSummary(["evidence", "x"])).toContain("supporting article evidence");
  });
});
