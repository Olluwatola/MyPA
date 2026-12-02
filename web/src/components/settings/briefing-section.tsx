"use client";

import type { ReactNode } from "react";

import { ChevronDownIcon } from "lucide-react";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Skeleton } from "@/components/ui/skeleton";
import { Switch } from "@/components/ui/switch";
import { useBriefingSettings, useUpdateBriefingSettings } from "@/lib/settings/queries";
import { InlineError } from "./inline-error";
import { SettingsSection } from "./section";

/** The IANA zone list the browser knows, with the user's current zone guaranteed present. */
function timeZones(current: string): string[] {
  const supported = (Intl as unknown as { supportedValuesOf?: (key: string) => string[] }).supportedValuesOf;
  const zones = supported ? supported("timeZone") : [];
  return zones.includes(current) ? zones : [current, ...zones];
}

/** "Next briefing: Mon 7:00 AM" in the user's zone.
 * shortcut: shows weekday + time rather than the plan's relative "Tomorrow" phrasing — a relative
 * formatter isn't worth a dependency for one line. Upgrade if the relative wording is wanted. */
function nextBriefingLabel(iso: string, timezone: string): string {
  const formatted = new Intl.DateTimeFormat(undefined, {
    weekday: "short",
    hour: "numeric",
    minute: "2-digit",
    timeZone: timezone,
  }).format(new Date(iso));
  return `Next briefing: ${formatted}`;
}

export function BriefingSection() {
  const settings = useBriefingSettings();
  const update = useUpdateBriefingSettings();

  let body: ReactNode;
  if (settings.isPending) {
    body = (
      <div aria-busy="true" aria-label="Loading" className="flex flex-col gap-4">
        <Skeleton className="h-6 w-full" />
        <Skeleton className="h-10 w-40" />
        <Skeleton className="h-10 w-full" />
      </div>
    );
  } else if (settings.isError) {
    body = (
      <div className="flex flex-col items-start gap-3">
        <InlineError>Couldn&apos;t load your briefing schedule. Check your connection and try again.</InlineError>
        <Button variant="outline" size="sm" onClick={() => settings.refetch()}>
          Try again
        </Button>
      </div>
    );
  } else {
    const data = settings.data;
    body = (
      <div className="flex flex-col gap-4">
        <div className="flex items-center justify-between gap-4 border-b border-border py-3">
          <label htmlFor="briefing-enabled" className="text-sm font-medium text-ink">
            Send me a morning briefing
          </label>
          <Switch
            id="briefing-enabled"
            checked={data.briefing_enabled}
            disabled={update.isPending}
            onCheckedChange={(next) => update.mutate({ briefing_enabled: next })}
          />
        </div>

        <div className="flex flex-col gap-2">
          <Label htmlFor="briefing-time">Time</Label>
          <Input
            id="briefing-time"
            type="time"
            className="w-40"
            value={data.briefing_time.slice(0, 5)}
            onChange={(event) => event.target.value && update.mutate({ briefing_time: event.target.value })}
          />
        </div>

        <div className="flex flex-col gap-2">
          <Label htmlFor="briefing-timezone">Time zone</Label>
          {/* Native select: the IANA list is ~400 entries — far cheaper than radix items. */}
          <div className="relative w-full">
            <select
              id="briefing-timezone"
              value={data.timezone}
              onChange={(event) => update.mutate({ timezone: event.target.value })}
              className="h-10 w-full appearance-none rounded-md border border-border-strong bg-surface pr-9 pl-3 text-body text-ink outline-offset-0 pointer-coarse:h-11"
            >
              {timeZones(data.timezone).map((zone) => (
                <option key={zone} value={zone}>
                  {zone.replace(/_/g, " ")}
                </option>
              ))}
            </select>
            <ChevronDownIcon
              aria-hidden
              className="pointer-events-none absolute top-1/2 right-3 size-4 -translate-y-1/2 text-ink-2"
            />
          </div>
        </div>

        {data.briefing_enabled && data.next_briefing_at && (
          <p className="text-sm text-ink-2">{nextBriefingLabel(data.next_briefing_at, data.timezone)}</p>
        )}
      </div>
    );
  }

  return (
    <SettingsSection id="briefing" title="Briefing schedule" description="When MyPA sends your morning briefing.">
      {body}
    </SettingsSection>
  );
}
