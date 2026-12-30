import { describe, expect, it } from "vitest";

import { formatTime } from "./format";

describe("formatTime", () => {
  it.each([
    ["2026-12-01T09:02:00Z", "UTC", "9:02 AM"],
    ["2026-12-01T15:00:00Z", "UTC", "3:00 PM"],
    ["2026-12-01T00:05:00Z", "UTC", "12:05 AM"],
    ["2026-12-01T12:00:00Z", "UTC", "12:00 PM"],
    ["2026-12-01T11:30:00Z", "Africa/Lagos", "12:30 PM"],
  ])("shows %s in %s as %s", (iso, timeZone, expected) => {
    // Some ICU versions put a narrow no-break space before AM/PM.
    expect(formatTime(iso, timeZone).replace(/\s/g, " ")).toBe(expected);
  });
});
