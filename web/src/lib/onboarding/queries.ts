"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";

import { api } from "@/lib/api/client";
import { errorMessage, unwrap } from "@/lib/api/errors";
import { queryKeys, STALE_TIME } from "@/lib/api/query-config";
import type { components } from "@/lib/api/schema";
import { leaveAppFor } from "@/lib/browser";

type OnboardingStatus = components["schemas"]["OnboardingStatusRead"];
export type SuggestedGoal = components["schemas"]["SuggestedGoal"];
type OnboardingGoalsBody = components["schemas"]["OnboardingGoalsSubmitRequest"];

/** Plan §1.2: how often the wizard re-checks while the inbox read runs. */
export const ONBOARDING_POLL_MS = 5_000;
/** Plan §1.3: how often the Telegram step checks whether Start was pressed. */
export const TELEGRAM_POLL_MS = 3_000;
/** The backend's link-token lifetime (TELEGRAM_LINK_TOKEN_TTL_SECONDS = 900). */
export const TELEGRAM_LINK_TTL_MS = 15 * 60_000;

// ---------------------------------------------------------------- queries

export function useIntegrationStatus({ pollMs }: { pollMs?: number } = {}) {
  return useQuery({
    queryKey: queryKeys.integrations,
    queryFn: async () => unwrap(await api.GET("/api/v1/integrations/status")),
    staleTime: STALE_TIME.integrations,
    refetchInterval: pollMs ?? false,
  });
}

/** Seeded at boot (auth-provider.tsx). Re-checked while the inbox read is `pending`. */
export function useOnboardingStatus() {
  return useQuery({
    queryKey: queryKeys.onboardingStatus,
    queryFn: async () => unwrap(await api.GET("/api/v1/onboarding/status")),
    staleTime: STALE_TIME.session,
    refetchInterval: (query) => (query.state.data?.onboarding_status === "pending" ? ONBOARDING_POLL_MS : false),
  });
}

/** The backend types the stored suggestions loosely (a JSON column); they're `SuggestedGoal`s. */
export function suggestionsOf(status: OnboardingStatus): SuggestedGoal[] {
  return (status.onboarding_suggested_goals ?? []) as SuggestedGoal[];
}

/**
 * Each GET mints a new one-time deep link, so it's fetched once per visit to the step and never
 * re-fetched in the background (a QR code changing while someone scans it would be confusing).
 * `dataUpdatedAt` is when it was minted, for the 15-minute expiry.
 */
export function useTelegramLink({ enabled }: { enabled: boolean }) {
  return useQuery({
    queryKey: queryKeys.telegramLink,
    queryFn: async () => unwrap(await api.GET("/api/v1/telegram/link")),
    enabled,
    staleTime: Infinity,
    gcTime: 0,
    refetchOnWindowFocus: false,
  });
}

/** N-30: goals the inbox read already created from email, so the goals step can mention them. */
export function useEmailGoalCount({ enabled }: { enabled: boolean }) {
  return useQuery({
    queryKey: queryKeys.goals.emailCount,
    queryFn: async () =>
      unwrap(await api.GET("/api/v1/goals", { params: { query: { source: "email", items_per_page: 1 } } }))
        .total_count,
    enabled,
    staleTime: STALE_TIME.goals,
  });
}

// ---------------------------------------------------------------- actions

/**
 * Asks the backend for the provider's consent URL and leaves the app for it; the backend's
 * callback brings the browser back to `/onboarding`. A plain call rather than a mutation: it
 * can't be held while offline, so offline shows the inline offline message instead.
 */
export function useConnect(provider: "google" | "notion") {
  const [pending, setPending] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const connect = async () => {
    setPending(true);
    setError(null);
    try {
      const options = { params: { query: { return_to: "onboarding" as const } } };
      const { authorize_url } = unwrap(
        provider === "google"
          ? await api.GET("/api/v1/integrations/google/connect", options)
          : await api.GET("/api/v1/integrations/notion/connect", options),
      );
      leaveAppFor(authorize_url);
      // Stays pending: the page is about to unload.
    } catch (caught) {
      setError(errorMessage(caught));
      setPending(false);
    }
  };

  return { connect, pending, error };
}

export function useDisconnectNotion() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async () => unwrap(await api.DELETE("/api/v1/integrations/notion")),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: queryKeys.integrations }),
  });
}

/**
 * "I'll finish this later": enters the app while goal synthesis keeps running in the background.
 * Sets the completed-at gate on the server but leaves `onboarding_status` alone, so a run that
 * finishes afterward still lands its suggestions for review in Settings.
 */
export function useProceedOnboarding() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async () => unwrap(await api.POST("/api/v1/onboarding/proceed")),
    networkMode: "always",
    meta: { inlineError: true },
    onSuccess: (status) => queryClient.setQueryData(queryKeys.onboardingStatus, status),
  });
}

/** "Try again" after a failed inbox read. */
export function useRetryOnboarding() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async () => unwrap(await api.POST("/api/v1/onboarding/run")),
    onSuccess: (status) => queryClient.setQueryData(queryKeys.onboardingStatus, status),
  });
}

/**
 * Finishes onboarding (also the goals step's "Skip"). It's the last action of the wizard, so it
 * isn't held while offline (`networkMode: "always"`): it fails at once and the step shows the
 * error inline.
 */
export function useSubmitOnboardingGoals() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async (body: OnboardingGoalsBody) => unwrap(await api.POST("/api/v1/onboarding/goals", { body })),
    networkMode: "always",
    meta: { inlineError: true },
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: queryKeys.goals.all });
      // Completing flips onboarding_status to "completed" — refetch so the Settings
      // goal-synthesis section hides itself.
      queryClient.invalidateQueries({ queryKey: queryKeys.onboardingStatus });
    },
  });
}
