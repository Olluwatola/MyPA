"use client";

import { Loader2Icon } from "lucide-react";

import { GoalSuggestionsForm } from "@/components/onboarding/goal-suggestions-form";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { errorMessage } from "@/lib/api/errors";
import {
  suggestionsOf,
  useOnboardingStatus,
  useRetryOnboarding,
  useSubmitOnboardingGoals,
} from "@/lib/onboarding/queries";
import { InlineError } from "./inline-error";
import { SettingsSection } from "./section";

const FORM_ID = "goal-synthesis";

/**
 * Lets a user who entered the app before goal synthesis finished ("I'll finish this later") review
 * and confirm the suggestions later. Hidden once confirmed (`completed`) — there's nothing left to
 * do. Only reachable by onboarded users, so a non-completed status here means synthesis is still
 * running, ready to review, or failed.
 */
export function GoalSynthesisSection() {
  const status = useOnboardingStatus();
  const submit = useSubmitOnboardingGoals();
  const retry = useRetryOnboarding();

  const onboardingStatus = status.data?.onboarding_status;
  if (onboardingStatus === "completed") return null;

  let body;
  if (status.isPending) {
    body = <Skeleton aria-busy="true" aria-label="Loading" className="h-40 w-full rounded-lg" />;
  } else if (status.isError) {
    body = (
      <div className="flex flex-col items-start gap-3">
        <InlineError>Couldn&apos;t load your suggested goals. Check your connection and try again.</InlineError>
        <Button variant="outline" size="sm" onClick={() => status.refetch()}>
          Try again
        </Button>
      </div>
    );
  } else if (onboardingStatus === "pending") {
    body = (
      <div role="status" className="flex items-start gap-3 rounded-lg bg-sunken p-5">
        <Loader2Icon aria-hidden className="mt-0.5 size-5 shrink-0 animate-spin text-accent" />
        <div className="flex flex-col gap-1">
          <p className="font-medium">Still reading your recent email and upcoming calendar…</p>
          <p className="text-sm text-ink-2">This can take a few minutes. Come back when it&apos;s ready.</p>
        </div>
      </div>
    );
  } else if (onboardingStatus === "not_started") {
    body = (
      <div className="flex flex-col items-start gap-3">
        <InlineError>Something went wrong reading your inbox.</InlineError>
        <Button variant="outline" size="sm" disabled={retry.isPending} onClick={() => retry.mutate()}>
          {retry.isPending && <Loader2Icon aria-hidden className="animate-spin" />}
          Try again
        </Button>
      </div>
    );
  } else {
    // ready
    body = (
      <div className="flex flex-col gap-6">
        <GoalSuggestionsForm
          suggestions={status.data ? suggestionsOf(status.data) : []}
          formId={FORM_ID}
          onSubmit={(payload) => submit.mutate(payload)}
        />
        {submit.isError && <InlineError>{errorMessage(submit.error)}</InlineError>}
        <Button type="submit" form={FORM_ID} className="self-start" disabled={submit.isPending}>
          {submit.isPending && <Loader2Icon aria-hidden className="animate-spin" />}
          Save goals
        </Button>
      </div>
    );
  }

  return (
    <SettingsSection
      id="goal-synthesis"
      title="Goal synthesis"
      description="Goals MyPA suggested from your email and calendar. Review and save them when you're ready."
    >
      {body}
    </SettingsSection>
  );
}
