import { describe, expect, it } from "vitest";

import { googleConnected, notConnected } from "@/test/onboarding-server";
import { firstOpenStep, previousStep, resolveStep, type IntegrationStatus } from "./steps";

function withGoogle(overrides: Partial<IntegrationStatus> = {}): IntegrationStatus {
  return { ...googleConnected(), ...overrides };
}

const telegramLinked = { telegram: { connected: true, linked_at: "2026-10-04T09:00:00Z" } };
const notionConnected = { notion: { connected: true, shared_page_count: 3, needs_reconnect: false } };

describe("firstOpenStep", () => {
  it.each([
    ["nothing connected", notConnected(), "google"],
    ["only email (calendar revoked)", { ...withGoogle(), calendar: { connected: false, needs_reconnect: false } }, "google"],
    ["Google only", withGoogle(), "telegram"],
    ["Google + Notion", withGoogle(notionConnected), "telegram"],
    ["Google + Telegram", withGoogle(telegramLinked), "notion"],
    ["everything", withGoogle({ ...telegramLinked, ...notionConnected }), "goals"],
  ] as const)("%s → %s", (_label, integrations, expected) => {
    expect(firstOpenStep(integrations)).toBe(expected);
  });
});

describe("resolveStep", () => {
  it("follows ?step= once Google is connected", () => {
    expect(resolveStep("notion", withGoogle())).toBe("notion");
    expect(resolveStep("google", withGoogle(telegramLinked))).toBe("google");
  });

  it("falls back to the first open step for a missing or unknown step", () => {
    expect(resolveStep(null, withGoogle(telegramLinked))).toBe("notion");
    expect(resolveStep("billing", withGoogle())).toBe("telegram");
  });

  it("never skips ahead of Google", () => {
    expect(resolveStep("goals", notConnected())).toBe("google");
    expect(resolveStep("telegram", notConnected())).toBe("google");
  });
});

describe("previousStep", () => {
  it("has no step before Google", () => {
    expect(previousStep("google")).toBeNull();
    expect(previousStep("goals")).toBe("notion");
  });
});
