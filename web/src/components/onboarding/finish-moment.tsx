"use client";

import { useQueryClient } from "@tanstack/react-query";
import { useRouter } from "next/navigation";
import { useEffect } from "react";

import { queryKeys } from "@/lib/api/query-config";
import { useAuth } from "@/lib/auth/use-session";

/** Long enough for the check to draw and the line to settle (design-system §6.2). */
export const FINISH_MOMENT_MS = 1200;

/**
 * Onboarding is already completed on the server. The session only learns it after the moment
 * plays — otherwise the route guard would send the user to /chat mid-animation (plan §1.8).
 * With reduced motion, the same screen shows without the draw or the rise.
 */
export function FinishMoment() {
  const { setOnboardingStatus } = useAuth();
  const router = useRouter();
  const queryClient = useQueryClient();

  useEffect(() => {
    const timer = setTimeout(() => {
      queryClient.invalidateQueries({ queryKey: queryKeys.onboardingStatus });
      setOnboardingStatus("completed");
      router.replace("/chat");
    }, FINISH_MOMENT_MS);
    return () => clearTimeout(timer);
  }, [queryClient, router, setOnboardingStatus]);

  return (
    <main className="flex min-h-dvh flex-col items-center justify-center gap-5 px-4">
      <svg aria-hidden viewBox="0 0 48 48" className="size-16 text-accent">
        <circle cx="24" cy="24" r="22" fill="none" stroke="currentColor" strokeOpacity="0.2" strokeWidth="2" />
        <path
          d="M15 24.5l6.5 6.5L33 18"
          pathLength={1}
          fill="none"
          stroke="currentColor"
          strokeWidth="3"
          strokeLinecap="round"
          strokeLinejoin="round"
          strokeDasharray="1"
          className="motion-safe:animate-draw"
        />
      </svg>
      <p role="status" className="font-serif text-display font-medium motion-safe:animate-rise-in">
        You&apos;re set.
      </p>
    </main>
  );
}
