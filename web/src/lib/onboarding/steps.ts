import type { components } from "@/lib/api/schema";

export type IntegrationStatus = components["schemas"]["IntegrationStatusRead"];

/** Plan §1.1: Google → Telegram → Notion → goals. Goals are last because submitting them finishes onboarding. */
export const STEPS = ["google", "telegram", "notion", "goals"] as const;
export type Step = (typeof STEPS)[number];

export const STEP_LABEL: Record<Step, string> = {
  google: "Connect email and calendar",
  telegram: "Connect Telegram",
  notion: "Connect Notion",
  goals: "Choose your goals",
};

/** The inbox read needs both Gmail and Calendar (one Google consent connects both). */
export function isGoogleConnected(integrations: IntegrationStatus): boolean {
  return integrations.email.connected && integrations.calendar.connected;
}

/**
 * Where the wizard opens when the URL has no step: the first step that isn't done. A step the
 * user skipped earlier shows once more (plan §1.8).
 */
export function firstOpenStep(integrations: IntegrationStatus): Step {
  if (!isGoogleConnected(integrations)) return "google";
  if (!integrations.telegram.connected) return "telegram";
  if (!integrations.notion.connected) return "notion";
  return "goals";
}

/** The step to show for `?step=`. Nothing is reachable before Google is connected (it's required). */
export function resolveStep(param: string | null, integrations: IntegrationStatus): Step {
  if (!isGoogleConnected(integrations)) return "google";
  return STEPS.includes(param as Step) ? (param as Step) : firstOpenStep(integrations);
}

export function stepNumber(step: Step): number {
  return STEPS.indexOf(step) + 1;
}

export function previousStep(step: Step): Step | null {
  return STEPS[STEPS.indexOf(step) - 1] ?? null;
}
