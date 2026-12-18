import { describe, expect, it } from "vitest";

import {
  DEFAULT_TIMEZONE, UUID_RE, badgeCount, deliveryLabel, hourLabel, scheduleSummary, timezoneOptions, unreadLabel, whenText,
} from "@/lib/notifications";

describe("notification helpers", () => {
  it("caps the unread badge and labels the bell for screen readers", () => {
    expect(badgeCount(0)).toBeNull();
    expect(badgeCount(3)).toBe("3");
    expect(badgeCount(250)).toBe("99+");
    expect(unreadLabel(0)).toBe("Notifications");
    expect(unreadLabel(2)).toBe("Notifications, 2 unread");
  });

  it("summarises the default schedule as Monday 09:00 Asia/Kolkata", () => {
    expect(scheduleSummary({ digest_frequency: "weekly", delivery_hour: 9, delivery_weekday: 0, timezone: DEFAULT_TIMEZONE }))
      .toBe("Every Monday at 09:00 (Asia/Kolkata)");
    expect(scheduleSummary({ digest_frequency: "daily", delivery_hour: 18, delivery_weekday: 0, timezone: "UTC" })).toBe("Every day at 18:00 (UTC)");
    expect(scheduleSummary({ digest_frequency: "disabled", delivery_hour: 9, delivery_weekday: 0, timezone: "UTC" })).toBe("Digests are turned off.");
    expect(hourLabel(7)).toBe("07:00");
  });

  it("never presents simulated or unknown deliveries as delivered", () => {
    expect(deliveryLabel("simulated")).toBe("Simulated");
    expect(deliveryLabel("unknown")).toBe("Unknown");
    expect(deliveryLabel("sent")).toBe("Sent");
    expect(deliveryLabel(undefined)).toBe("Not requested");
  });

  it("always offers the default timezone and validates ids and dates defensively", () => {
    expect(timezoneOptions()).toContain(DEFAULT_TIMEZONE);
    expect(UUID_RE.test("123e4567-e89b-12d3-a456-426614174000")).toBe(true);
    expect(UUID_RE.test("../../etc/passwd")).toBe(false);
    expect(whenText(null)).toBe("—");
    expect(whenText("not-a-date")).toBe("—");
  });
});
