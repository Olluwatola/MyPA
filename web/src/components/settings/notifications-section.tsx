"use client";

import { TriangleAlertIcon } from "lucide-react";
import type { ReactNode } from "react";

import { Button } from "@/components/ui/button";
import { Switch } from "@/components/ui/switch";
import {
  useNotificationSettings,
  useUpdateNotificationSettings,
  type NotificationSettings,
  type NotificationSettingsUpdate,
} from "@/lib/settings/queries";
import { InlineError } from "./inline-error";
import { SettingsRowsSkeleton, SettingsSection } from "./section";

type ToggleType = keyof NotificationSettingsUpdate;

const TOGGLES: { type: ToggleType; label: string; description: string }[] = [
  { type: "briefing", label: "Morning briefing", description: "Your daily briefing, sent to Telegram too." },
  { type: "scouring", label: "Free-time suggestions", description: "Proactive gap-fill ideas, sent to Telegram too." },
];

function ToggleRow({
  label,
  description,
  checked,
  disabled,
  onChange,
}: {
  label: string;
  description: string;
  checked: boolean;
  disabled: boolean;
  onChange: (next: boolean) => void;
}) {
  const id = `notify-${label.replace(/\s+/g, "-").toLowerCase()}`;
  return (
    <div className="flex items-center justify-between gap-4 border-b border-border py-3 last:border-b-0">
      <div className="flex min-w-0 flex-col">
        <label htmlFor={id} className="text-sm font-medium text-ink">
          {label}
        </label>
        <span className="text-sm text-ink-2">{description}</span>
      </div>
      <Switch id={id} checked={checked} disabled={disabled} onCheckedChange={onChange} />
    </div>
  );
}

export function NotificationsSection() {
  const settings = useNotificationSettings();
  const update = useUpdateNotificationSettings();

  let body: ReactNode;
  if (settings.isPending) {
    body = <SettingsRowsSkeleton rows={2} />;
  } else if (settings.isError) {
    body = (
      <div className="flex flex-col items-start gap-3">
        <InlineError>Couldn&apos;t load your notification settings. Check your connection and try again.</InlineError>
        <Button variant="outline" size="sm" onClick={() => settings.refetch()}>
          Try again
        </Button>
      </div>
    );
  } else {
    const data: NotificationSettings = settings.data;
    const unlinked = !data.telegram_linked;
    const unhealthy = data.telegram_health?.healthy === false;

    body = (
      <div className="flex flex-col gap-3">
        {unhealthy && (
          <p
            role="status"
            className="flex items-start gap-2 rounded-md bg-warning-soft px-3 py-2 text-sm text-warning"
          >
            <TriangleAlertIcon aria-hidden className="mt-0.5 size-4 shrink-0" />
            <span>Telegram isn&apos;t receiving messages. Reconnect it under Integrations above.</span>
          </p>
        )}
        <div className="flex flex-col">
          {TOGGLES.map(({ type, label, description }) => (
            <ToggleRow
              key={type}
              label={label}
              description={description}
              checked={data[type]}
              disabled={unlinked || update.isPending}
              onChange={(next) => update.mutate({ [type]: next })}
            />
          ))}
        </div>
        <p className="text-sm text-ink-2">
          {unlinked
            ? "Connect Telegram under Integrations above to turn these on. In-app notifications are always on."
            : "In-app notifications are always on."}
        </p>
      </div>
    );
  }

  return (
    <SettingsSection
      id="notifications"
      title="Notifications"
      description="Choose what MyPA also sends you on Telegram."
    >
      {body}
    </SettingsSection>
  );
}
