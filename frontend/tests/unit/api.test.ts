import { describe, expect, it } from "vitest";

import { fieldErrorsFrom422, homeFor } from "@/lib/api";

describe("homeFor", () => {
  it("routes incomplete onboarding to /onboarding", () => {
    expect(homeFor({ onboarding_completed: false })).toBe("/onboarding");
  });
  it("routes completed onboarding to /dashboard", () => {
    expect(homeFor({ onboarding_completed: true })).toBe("/dashboard");
  });
});

describe("fieldErrorsFrom422", () => {
  it("maps FastAPI body errors to fields (first message wins)", () => {
    const detail = [
      { type: "value_error", loc: ["body", "ig_handle"], msg: "Value error, Instagram usernames use 1-30 ..." },
      { type: "too_short", loc: ["body", "categories"], msg: "List should have at least 1 item" },
      { type: "x", loc: ["body", "categories"], msg: "second" },
    ];
    expect(fieldErrorsFrom422(detail)).toEqual({
      ig_handle: "Instagram usernames use 1-30 ...",
      categories: "List should have at least 1 item",
    });
  });
  it("ignores non-list details", () => {
    expect(fieldErrorsFrom422("nope")).toEqual({});
  });
});
