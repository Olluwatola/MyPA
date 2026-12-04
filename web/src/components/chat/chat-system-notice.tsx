"use client";

import { SparklesIcon, TriangleAlertIcon } from "lucide-react";
import Link from "next/link";

import { useIntegrationStatus, useOnboardingStatus } from "@/lib/onboarding/queries";

function NoticeLine({ icon, children }: { icon: React.ReactNode; children: React.ReactNode }) {
  return (
    <p className="flex items-center justify-center gap-1.5 text-center text-xs text-ink-2">
      {icon}
      {children}
    </p>
  );
}

/**
 * The feed's quiet system lines (design-system §7.1): centered, with a Settings link.
 * - A connection whose token has died (`needs_reconnect`, set by the backend on a failed refresh) —
 *   not one simply never connected.
 * - Suggested goals ready to review, for a user who entered the app while synthesis was still
 *   running (status `ready`; see Settings → Goal synthesis).
 */
export function ChatSystemNotice() {
  const { data } = useIntegrationStatus();
  const onboarding = useOnboardingStatus();

  const dropped = data && (data.email.needs_reconnect || data.calendar.needs_reconnect);
  const goalsReady = onboarding.data?.onboarding_status === "ready";
  if (!dropped && !goalsReady) return null;

  return (
    <>
      {dropped && (
        <NoticeLine icon={<TriangleAlertIcon aria-hidden className="size-4 text-warning" />}>
          {data.email.needs_reconnect ? "Gmail" : "Google Calendar"} disconnected.{" "}
          <Link href="/settings" className="text-accent underline underline-offset-2">
            Reconnect in Settings
          </Link>
        </NoticeLine>
      )}
      {goalsReady && (
        <NoticeLine icon={<SparklesIcon aria-hidden className="size-4 text-accent" />}>
          Your suggested goals are ready.{" "}
          <Link href="/settings" className="text-accent underline underline-offset-2">
            Review in Settings
          </Link>
        </NoticeLine>
      )}
    </>
  );
}
