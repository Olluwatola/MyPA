"use client";

import { zodResolver } from "@hookform/resolvers/zod";
import { PlusIcon } from "lucide-react";
import { Controller, useFieldArray, useForm } from "react-hook-form";

import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Form, FormControl, FormField, FormItem, FormMessage } from "@/components/ui/form";
import { Input } from "@/components/ui/input";
import { HORIZON_LABEL } from "@/lib/goals/labels";
import type { components } from "@/lib/api/schema";
import {
  EMPTY_ONBOARDING_GOALS,
  onboardingGoalsSchema,
  toSubmitBody,
  type OnboardingGoalsInput,
  type OnboardingGoalsValues,
} from "@/lib/onboarding/form-schema";
import { useEmailGoalCount, type SuggestedGoal } from "@/lib/onboarding/queries";

type OnboardingGoalsBody = components["schemas"]["OnboardingGoalsSubmitRequest"];

/**
 * The `ready`-state goal picker shared by the onboarding wizard's goals step and the Settings
 * "Goal synthesis" section: the suggestion checklist + "your own goals" rows. It owns the form
 * but not the submit button — the caller renders a button with `form={formId}` and its own label,
 * and gets the composed body through `onSubmit`.
 */
export function GoalSuggestionsForm({
  suggestions,
  formId,
  onSubmit,
}: {
  suggestions: SuggestedGoal[];
  formId: string;
  onSubmit: (body: OnboardingGoalsBody) => void;
}) {
  const emailGoalCount = useEmailGoalCount({ enabled: true });
  const form = useForm<OnboardingGoalsInput, unknown, OnboardingGoalsValues>({
    resolver: zodResolver(onboardingGoalsSchema),
    defaultValues: EMPTY_ONBOARDING_GOALS,
  });
  const extra = useFieldArray({ control: form.control, name: "extra" });
  const submit = form.handleSubmit((values) => onSubmit(toSubmitBody(values, suggestions)));

  return (
    <Form {...form}>
      <form id={formId} onSubmit={submit} noValidate className="flex flex-col gap-6">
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
  );
}
