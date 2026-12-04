"use client";

import { Loader2Icon } from "lucide-react";
import { useEffect, useRef } from "react";

import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { errorMessage } from "@/lib/api/errors";
import {
  suggestionsOf,
  useOnboardingStatus,
  useProceedOnboarding,
  useRetryOnboarding,
  useSubmitOnboardingGoals,
} from "@/lib/onboarding/queries";
import { GoalSuggestionsForm } from "./goal-suggestions-form";
import { InlineError, StepFooter, StepIntro, type StepProps } from "./step-parts";

export const READING_INBOX_TEXT = "Reading your recent email and upcoming calendar…";

const FORM_ID = "onboarding-goals";

/**
 * Step 4. "Finish" (at `ready`) confirms the goals and completes synthesis; "I'll finish this later"
 * enters the app with synthesis still running — it lands in Settings → Goal synthesis for review.
 */
export function GoalsStep({ goTo, announce, onFinished }: StepProps & { onFinished: () => void }) {
  const status = useOnboardingStatus();
  const retry = useRetryOnboarding();
  const submit = useSubmitOnboardingGoals();
  const proceed = useProceedOnboarding();

  const onboardingStatus = status.data?.onboarding_status;
  const suggestions = status.data ? suggestionsOf(status.data) : [];

  const wasReady = useRef(onboardingStatus === "ready");
  useEffect(() => {
    if (onboardingStatus === "ready" && !wasReady.current) announce("Your suggested goals are ready");
    wasReady.current = onboardingStatus === "ready";
  }, [onboardingStatus, announce]);

  return (
    <section className="flex flex-col gap-6">
      <StepIntro title="What are you working toward?">
        <p>Pick the goals that matter to you. MyPA connects related tasks to them.</p>
      </StepIntro>

      {onboardingStatus === "ready" ? (
        <GoalSuggestionsForm
          suggestions={suggestions}
          formId={FORM_ID}
          onSubmit={(body) => submit.mutate(body, { onSuccess: onFinished })}
        />
      ) : onboardingStatus === "pending" ? (
        <div role="status" className="flex items-start gap-3 rounded-lg bg-sunken p-5">
          <Loader2Icon aria-hidden className="mt-0.5 size-5 shrink-0 animate-spin text-accent" />
          <div className="flex flex-col gap-1">
            <p className="font-medium">{READING_INBOX_TEXT}</p>
            <p className="text-sm text-ink-2">
              This can take a few minutes. You can leave this page — we&apos;ll keep going.
            </p>
          </div>
        </div>
      ) : onboardingStatus === "not_started" ? (
        <div className="flex flex-col items-start gap-3">
          <InlineError>Something went wrong reading your inbox.</InlineError>
          <Button variant="outline" disabled={retry.isPending} onClick={() => retry.mutate()}>
            {retry.isPending && <Loader2Icon aria-hidden className="animate-spin" />}
            Try again
          </Button>
        </div>
      ) : (
        <Skeleton aria-busy="true" aria-label="Loading" className="h-40 w-full rounded-lg" />
      )}

      {(submit.isError || proceed.isError) && (
        <InlineError>{errorMessage(submit.error ?? proceed.error)}</InlineError>
      )}

      <StepFooter onBack={() => goTo("notion")}>
        <Button
          variant="ghost"
          disabled={submit.isPending || proceed.isPending}
          onClick={() => proceed.mutate(undefined, { onSuccess: onFinished })}
        >
          {proceed.isPending && <Loader2Icon aria-hidden className="animate-spin" />}
          I&apos;ll finish this later
        </Button>
        {onboardingStatus === "ready" && (
          <Button type="submit" form={FORM_ID} disabled={submit.isPending || proceed.isPending}>
            {submit.isPending && <Loader2Icon aria-hidden className="animate-spin" />}
            Finish
          </Button>
        )}
      </StepFooter>
    </section>
  );
}
