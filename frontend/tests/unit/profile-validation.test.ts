import { describe, expect, it } from "vitest";

import {
  AUDIENCE_SIZE_MAX,
  normalizeIgHandle,
  parseAudienceSize,
  validateProfileForm,
  type ProfileFormValues,
} from "@/lib/profile-validation";

const allowed = new Set(["technology", "gaming", "other"]);
const valid: ProfileFormValues = {
  displayName: "Ada",
  categories: ["technology"],
  audienceSize: "12,500",
  igHandle: "@Ada.Creates",
  acceptTerms: true,
};

describe("normalizeIgHandle", () => {
  it.each([
    ["  @Ada.Creates_ ", "ada.creates_"],
    ["ADA", "ada"],
    ["@@double", "@double"],
    ["", ""],
  ])("%j -> %j", (input, expected) => expect(normalizeIgHandle(input)).toBe(expected));
});

describe("parseAudienceSize", () => {
  it.each([
    ["0", 0],
    ["12500", 12500],
    ["12,500", 12500],
    [String(AUDIENCE_SIZE_MAX), AUDIENCE_SIZE_MAX],
  ])("accepts %j", (input, expected) => expect(parseAudienceSize(input)).toBe(expected));

  it.each(["", "-1", "10.5", "1e3", "abc", String(AUDIENCE_SIZE_MAX + 1)])("rejects %j", (input) =>
    expect(parseAudienceSize(input)).toBeNull(),
  );
});

describe("validateProfileForm", () => {
  it("accepts a valid form", () => {
    expect(validateProfileForm(valid, allowed, { requireTerms: true })).toEqual({});
  });

  it.each<[Partial<ProfileFormValues>, string]>([
    [{ displayName: "   " }, "display_name"],
    [{ displayName: "x".repeat(101) }, "display_name"],
    [{ categories: [] }, "categories"],
    [{ categories: ["technology", "technology"] }, "categories"],
    [{ categories: ["crypto"] }, "categories"],
    [{ audienceSize: "-5" }, "audience_size"],
    [{ igHandle: "has space" }, "ig_handle"],
    [{ igHandle: ".leading" }, "ig_handle"],
    [{ igHandle: "trailing." }, "ig_handle"],
    [{ igHandle: "double..dot" }, "ig_handle"],
    [{ igHandle: "a".repeat(31) }, "ig_handle"],
    [{ acceptTerms: false }, "accept_terms"],
  ])("rejects %j (%s)", (override, field) => {
    const errors = validateProfileForm({ ...valid, ...override }, allowed, { requireTerms: true });
    expect(Object.keys(errors)).toEqual([field]);
  });

  it("does not require terms when updating", () => {
    expect(validateProfileForm({ ...valid, acceptTerms: false }, allowed, { requireTerms: false })).toEqual({});
  });
});
