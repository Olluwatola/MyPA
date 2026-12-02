"use client";

import { TriangleAlertIcon } from "lucide-react";
import Link from "next/link";

import { useIntegrationStatus } from "@/lib/onboarding/queries";

/**
 * The feed's integration-disconnected system line (design-system §7.1): centered, quiet, with a
 * Settings link. Shown when Google is no longer connected — by the time a user reaches chat it was
 * connected in onboarding, so `connected: false` means it dropped.
 *
 * shortcut: GoogleIntegrationStatus only exposes `connected`, so this can't tell "dropped" from
 * "never connected"; upgrade when the status carries a needs-reconnect flag.
 */
export function ChatSystemNotice() {
  const { data } = useIntegrationStatus();
  const disconnected = data && (!data.email.connected || !data.calendar.connected);
  if (!disconnected) return null;

  const what = !data.email.connected ? "Gmail" : "Google Calendar";
  return (
    <p className="flex items-center justify-center gap-1.5 text-center text-xs text-ink-2">
      <TriangleAlertIcon aria-hidden className="size-4 text-warning" />
      {what} disconnected.{" "}
      <Link href="/settings" className="text-accent underline underline-offset-2">
        Reconnect in Settings
      </Link>
    </p>
  );
}
