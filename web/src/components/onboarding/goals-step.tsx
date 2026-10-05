"use client";

import { zodResolver } from "@hookform/resolvers/zod";
import { Loader2Icon, PlusIcon } from "lucide-react";
import { useEffect, useRef } from "react";
import { Controller, useFieldArray, useForm } from "react-hook-form";

import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Form, FormControl, FormField, FormItem, FormMessage } from "@/components/ui/form";
import { Input } from "@/components/ui/input";
import { Skeleton } from "@/components/ui/skeleton";
import { errorMessage } from "@/lib/api/errors";
import { HORIZON_LABEL } from "@/lib/goals/labels";
import {
  EMPTY_ONBOARDING_GOALS,
  onboardingGoalsSchema,
  SKIP_BODY,
  toSubmitBody,
  type OnboardingGoalsInput,
  type OnboardingGoalsValues,
} from "@/lib/onboarding/form-schema";
import {
  suggestionsOf,
  useEmailGoalCount,
  useOnboardingStatus,
  useRetryOnboarding,
  useSubmitOnboardingGoals,
} from "@/lib/onboarding/queries";
import { InlineError, StepFooter, StepIntro, type StepProps } from "./step-parts";

export const READING_INBOX_TEXT = "Reading your recent email and upcoming calendar…";

const FORM_ID = "onboarding-goals";

/**
 * Step 4. Submitting (Finish or Skip) marks onboarding completed, which is why it's the last step.
 * While the inbox read runs there's nothing to tick yet, so only Skip is offered (plan §1.2).
 */
export function GoalsStep({ goTo, announce, onFinished }: StepProps & { onFinished: () => void }) {
  const status = useOnboardingStatus();
  const emailGoalCount = useEmailGoalCount({ enabled: true });
  const retry = useRetryOnboarding();
  const submit = useSubmitOnboardingGoals();
  const form = useForm<OnboardingGoalsInput, unknown, OnboardingGoalsValues>({
    resolver: zodResolver(onboardingGoalsSchema),
    defaultValues: EMPTY_ONBOARDING_GOALS,
  });
  const extra = useFieldArray({ control: form.control, name: "extra" });

  const onboardingStatus = status.data?.onboarding_status;
  const suggestions = status.data ? suggestionsOf(status.data) : [];

  const wasReady = useRef(onboardingStatus === "ready");
  useEffect(() => {
    if (onboardingStatus === "ready" && !wasReady.current) announce("Your suggested goals are ready");
    wasReady.current = onboardingStatus === "ready";
  }, [onboardingStatus, announce]);

  const skipping = submit.isPending && submit.variables === SKIP_BODY;
  const finishing = submit.isPending && !skipping;
  const onFinish = form.handleSubmit((values) =>
    submit.mutate(toSubmitBody(values, suggestions), { onSuccess: onFinished }),
  );

  return (
    <section className="flex flex-col gap-6">
      <StepIntro title="What are you working toward?">
        <p>Pick the goals that matter to you. MyPA connects related tasks to them.</p>
      </StepIntro>

      {onboardingStatus === "ready" ? (
        <Form {...form}>
          <form id={FORM_ID} onSubmit={onFinish} noValidate className="flex flex-col gap-6">
            {(emailGoalCount.data ?? 0) > 0 && (
              <p className="rounded-lg bg-accent-soft px-4 py-3 text-sm text-accent-ink">
                {emailGoalCount.data === 1
                  ? "We already added 1 goal from your email. You'll find it on the Goals page."
                  : `We already added ${emailGoalCount.data} goals from your email. You'll find them on the Goals page.`}
              </p>
            )}

            {suggestions.length > 0 ? (
              <fieldset className="flex flex-col">
                <legend className="mb-2 text-heading">Suggested from your email and calendar</legend>
                <Controller
                  control={form.control}
                  name="checked"
                  render={({ field }) => (
                    <>
                      {suggestions.map((suggestion, index) => {
                        const id = String(index);
                        return (
                          <label
                            key={id}
                            className="-mx-3 flex min-h-11 cursor-pointer items-start gap-3 rounded-md px-3 py-2.5 transition-colors hover:bg-muted"
                          >
                            <Checkbox
                              className="mt-0.5"
                              checked={field.value.includes(id)}
                              onCheckedChange={(checked) =>
                                field.onChange(
                                  checked === true ? [...field.value, id] : field.value.filter((v) => v !== id),
                                )
                              }
                            />
                            <span className="flex flex-col gap-0.5">
                              <span className="text-sm font-medium">{suggestion.title}</span>
                              {suggestion.description && (
                                <span className="text-sm text-ink-2">{suggestion.description}</span>
                              )}
                              {suggestion.horizon && (
                                <span className="text-xs text-ink-3">{HORIZON_LABEL[suggestion.horizon]}</span>
                              )}
                            </span>
                          </label>
                        );
                      })}
                    </>
                  )}
                />
              </fieldset>
            ) : (
              <p className="text-ink-2">MyPA didn&apos;t find any goals to suggest. Add your own below, or skip for now.</p>
            )}

            <fieldset className="flex flex-col gap-3">
              <legend className="mb-2 text-heading">Your own goals</legend>
              {extra.fields.map((row, index) => (
                <FormField
                  key={row.id}
                  control={form.control}
                  name={`extra.${index}.title`}
                  render={({ field }) => (
                    <FormItem>
                      <FormControl>
                        <Input
                          aria-label={`Your goal ${index + 1}`}
                          placeholder={index === 0 ? "e.g. Run a half marathon in the spring" : undefined}
                          {...field}
                        />
                      </FormControl>
                      <FormMessage />
                    </FormItem>
                  )}
                />
              ))}
              <div>
                <Button type="button" variant="ghost" size="sm" className="-ml-2.5" onClick={() => extra.append({ title: "" })}>
                  <PlusIcon aria-hidden />
                  Add another
                </Button>
              </div>
            </fieldset>
          </form>
        </Form>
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

      {submit.isError && <InlineError>{errorMessage(submit.error)}</InlineError>}

      <StepFooter onBack={() => goTo("notion")}>
        <Button
          variant="ghost"
          disabled={submit.isPending}
          onClick={() => submit.mutate(SKIP_BODY, { onSuccess: onFinished })}
        >
          {skipping && <Loader2Icon aria-hidden className="animate-spin" />}
          Skip for now — I&apos;ll add goals later
        </Button>
        {onboardingStatus === "ready" && (
          <Button type="submit" form={FORM_ID} disabled={submit.isPending}>
            {finishing && <Loader2Icon aria-hidden className="animate-spin" />}
            Finish
          </Button>
        )}
      </StepFooter>
    </section>
  );
}
