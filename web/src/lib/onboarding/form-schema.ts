import { z } from "zod";

import type { components } from "@/lib/api/schema";
import type { SuggestedGoal } from "./queries";

type OnboardingGoalsBody = components["schemas"]["OnboardingGoalsSubmitRequest"];

export const onboardingGoalsSchema = z.object({
  /** Indexes (as strings) of the suggestions the user ticked. Nothing is pre-ticked (PRD §5.2). */
  checked: z.array(z.string()),
  /** Goals the user typed. Blank rows are dropped on submit, so only the length is checked. */
  extra: z.array(z.object({ title: z.string().trim().max(255, "Use 255 characters or fewer.") })),
});

export type OnboardingGoalsInput = z.input<typeof onboardingGoalsSchema>;
export type OnboardingGoalsValues = z.output<typeof onboardingGoalsSchema>;

export const EMPTY_ONBOARDING_GOALS: OnboardingGoalsInput = { checked: [], extra: [{ title: "" }] };

export function toSubmitBody(values: OnboardingGoalsValues, suggestions: SuggestedGoal[]): OnboardingGoalsBody {
  return {
    checked_suggestions: suggestions.filter((_, index) => values.checked.includes(String(index))),
    additional_goals: values.extra.filter(({ title }) => title !== "").map(({ title }) => ({ title })),
  };
}

/** "Skip for now": finishes onboarding without adding anything. */
export const SKIP_BODY: OnboardingGoalsBody = { checked_suggestions: [], additional_goals: [] };
