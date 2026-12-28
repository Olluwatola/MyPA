"use client";

import type { ReactNode } from "react";

import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Skeleton } from "@/components/ui/skeleton";
import { useBriefingSettings, useUpdateBriefingSettings } from "@/lib/settings/queries";
import { InlineError } from "./inline-error";
import { SettingsSection } from "./section";

/** Monday = 0, as the API counts them. */
const DAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];

const TIMES = [
  { key: "awake_start", label: "Awake from" },
  { key: "awake_end", label: "Awake until" },
  { key: "work_start", label: "Work starts" },
  { key: "work_end", label: "Work ends" },
] as const;

export function HoursSection() {
  const settings = useBriefingSettings();
  const update = useUpdateBriefingSettings();

  let body: ReactNode;
  if (settings.isPending) {
    body = (
      <div aria-busy="true" aria-label="Loading" className="flex flex-col gap-4">
        <Skeleton className="h-10 w-full" />
        <Skeleton className="h-10 w-full" />
      </div>
    );
  } else if (settings.isError) {
    body = (
      <div className="flex flex-col items-start gap-3">
        <InlineError>Couldn&apos;t load your hours. Check your connection and try again.</InlineError>
        <Button variant="outline" size="sm" onClick={() => settings.refetch()}>
          Try again
        </Button>
      </div>
    );
  } else {
    const data = settings.data;
    body = (
      <div className="flex flex-col gap-4">
        <div className="grid grid-cols-2 gap-4 sm:max-w-sm">
          {TIMES.map(({ key, label }) => (
            <div key={key} className="flex flex-col gap-2">
              <Label htmlFor={key}>{label}</Label>
              <Input
                id={key}
                type="time"
                value={data[key].slice(0, 5)}
                onChange={(event) => event.target.value && update.mutate({ [key]: event.target.value })}
              />
            </div>
          ))}
        </div>

        <fieldset className="flex flex-col gap-2">
          <legend className="mb-2 text-sm font-medium text-ink">Work days</legend>
          <div className="flex flex-wrap gap-x-4 gap-y-3">
            {DAYS.map((day, index) => (
              <label key={day} className="flex items-center gap-2 text-sm text-ink">
                <Checkbox
                  checked={data.work_days.includes(index)}
                  disabled={update.isPending}
                  onCheckedChange={(checked) =>
                    update.mutate({
                      work_days: checked
                        ? [...data.work_days, index].sort()
                        : data.work_days.filter((d) => d !== index),
                    })
                  }
                />
                {day}
              </label>
            ))}
          </div>
        </fieldset>
      </div>
    );
  }

  return (
    <SettingsSection
      id="hours"
      title="Your hours"
      description="Free-time suggestions only reach you when you're awake and off work. Times use your time zone."
    >
      {body}
    </SettingsSection>
  );
}
