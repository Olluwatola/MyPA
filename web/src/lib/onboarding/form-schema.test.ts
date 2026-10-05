import { describe, expect, it } from "vitest";

import { onboardingGoalsSchema, toSubmitBody } from "./form-schema";

const suggestions = [
  { title: "Close the seed round", horizon: "short_term" as const },
  { title: "Hire a designer" },
  { title: "Ship the mobile app", description: "Before the conference" },
];

describe("toSubmitBody", () => {
  it("sends only the ticked suggestions and the typed goals that aren't blank", () => {
    const values = onboardingGoalsSchema.parse({
      checked: ["2", "0"],
      extra: [{ title: "  Run a half marathon  " }, { title: "   " }, { title: "" }],
    });

    expect(toSubmitBody(values, suggestions)).toEqual({
      checked_suggestions: [suggestions[0], suggestions[2]],
      additional_goals: [{ title: "Run a half marathon" }],
    });
  });

  it("allows nothing at all", () => {
    const values = onboardingGoalsSchema.parse({ checked: [], extra: [{ title: "" }] });
    expect(toSubmitBody(values, suggestions)).toEqual({ checked_suggestions: [], additional_goals: [] });
  });

  it("rejects a typed goal over 255 characters", () => {
    const result = onboardingGoalsSchema.safeParse({ checked: [], extra: [{ title: "x".repeat(256) }] });
    expect(result.success).toBe(false);
  });
});
