"use client";

import { TriangleAlertIcon } from "lucide-react";
import Link from "next/link";

import { useIntegrationStatus } from "@/lib/onboarding/queries";

/**
 * The feed's integration-disconnected system line (design-system §7.1): centered, quiet, with a
 * Settings link. Shown only when a connection's token has actually died (`needs_reconnect`, set by
 * the backend on a failed refresh), not when an integration was simply never connected.
 */
export function ChatSystemNotice() {
  const { data } = useIntegrationStatus();
  const dropped = data && (data.email.needs_reconnect || data.calendar.needs_reconnect);
  if (!dropped) return null;

  const what = data.email.needs_reconnect ? "Gmail" : "Google Calendar";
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
