"use client";

import {
  useInfiniteQuery,
  useMutation,
  useQuery,
  useQueryClient,
  type InfiniteData,
} from "@tanstack/react-query";
import { useState } from "react";
import { toast } from "sonner";

import { api } from "@/lib/api/client";
import { errorMessage, unwrap } from "@/lib/api/errors";
import { queryKeys, STALE_TIME } from "@/lib/api/query-config";
import type { components } from "@/lib/api/schema";
import { leaveAppFor } from "@/lib/browser";

// The generic integration queries live in onboarding/queries (the F1.4 wizard runs the same OAuth
// dance); Settings shares their cache by reusing them rather than redefining the query keys.
export {
  TELEGRAM_LINK_TTL_MS,
  TELEGRAM_POLL_MS,
  useDisconnectNotion,
  useIntegrationStatus,
  useTelegramLink,
} from "@/lib/onboarding/queries";

// ---------------------------------------------------------------- integrations (actions)

/**
 * Asks the backend for the provider's consent URL and leaves the app for it; the callback returns
 * the browser to `/settings`. A plain call, not a mutation: it can't be held offline.
 *
 * shortcut: mirrors onboarding/queries `useConnect` with `return_to="settings"` — this feature's
 * lane excludes `src/lib/onboarding/`, so the shared hook can't be extracted here. Upgrade:
 * parameterise the onboarding hook with `returnTo` and import it, when F1.4 can be touched.
 */
export function useConnect(provider: "google" | "notion") {
  const [pending, setPending] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const connect = async () => {
    setPending(true);
    setError(null);
    try {
      const options = { params: { query: { return_to: "settings" as const } } };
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

/** Disconnects one Google scope (email or calendar); each has its own Settings row. */
export function useDisconnectGoogle() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async (integrationType: "email" | "calendar") =>
      unwrap(
        await api.DELETE("/api/v1/integrations/google/{integration_type}", {
          params: { path: { integration_type: integrationType } },
        }),
      ),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: queryKeys.integrations }),
  });
}

export function useUnlinkTelegram() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async () => unwrap(await api.DELETE("/api/v1/telegram/link")),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: queryKeys.integrations });
      // Unlinking clears telegram_linked + health, which gates the notification toggles.
      queryClient.invalidateQueries({ queryKey: notificationSettingsKey });
    },
  });
}

// ---------------------------------------------------------------- notifications

export type TelegramHealth = components["schemas"]["TelegramHealthRead"];
export type NotificationSettings = components["schemas"]["NotificationSettingsRead"];
export type NotificationSettingsUpdate = components["schemas"]["NotificationSettingsUpdate"];

export const notificationSettingsKey = ["notifications", "settings"] as const;

export function useNotificationSettings() {
  return useQuery({
    queryKey: notificationSettingsKey,
    queryFn: async () => unwrap(await api.GET("/api/v1/notifications/settings")),
    staleTime: STALE_TIME.integrations,
  });
}

export function useUpdateNotificationSettings() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async (body: NotificationSettingsUpdate) =>
      unwrap(await api.PATCH("/api/v1/notifications/settings", { body })),
    onMutate: async (body) => {
      await queryClient.cancelQueries({ queryKey: notificationSettingsKey });
      const previous = queryClient.getQueryData<NotificationSettings>(notificationSettingsKey);
      if (previous) {
        const applied = Object.fromEntries(Object.entries(body).filter(([, value]) => value != null));
        queryClient.setQueryData<NotificationSettings>(notificationSettingsKey, { ...previous, ...applied });
      }
      return { previous };
    },
    onError: (_error, _body, context) => {
      if (context?.previous) queryClient.setQueryData(notificationSettingsKey, context.previous);
    },
    onSuccess: (data) => queryClient.setQueryData(notificationSettingsKey, data),
  });
}

// ---------------------------------------------------------------- briefing schedule

type BriefingSettings = components["schemas"]["BriefingSettingsRead"];
type BriefingSettingsUpdate = components["schemas"]["BriefingSettingsUpdate"];

export const briefingSettingsKey = ["briefing", "settings"] as const;

export function useBriefingSettings() {
  return useQuery({
    queryKey: briefingSettingsKey,
    queryFn: async () => unwrap(await api.GET("/api/v1/briefing/settings")),
    staleTime: STALE_TIME.session,
  });
}

/** Optimistic for the edited field; `next_briefing_at` is recomputed server-side, so the success
 * response replaces the cache. The detail-is-rebuilt-from-the-response rule is the D-06 lesson. */
export function useUpdateBriefingSettings() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async (body: BriefingSettingsUpdate) => unwrap(await api.PATCH("/api/v1/briefing/settings", { body })),
    onMutate: async (body) => {
      await queryClient.cancelQueries({ queryKey: briefingSettingsKey });
      const previous = queryClient.getQueryData<BriefingSettings>(briefingSettingsKey);
      if (previous) {
        const applied = Object.fromEntries(Object.entries(body).filter(([, value]) => value != null));
        queryClient.setQueryData<BriefingSettings>(briefingSettingsKey, { ...previous, ...applied });
      }
      return { previous };
    },
    onError: (_error, _body, context) => {
      if (context?.previous) queryClient.setQueryData(briefingSettingsKey, context.previous);
    },
    onSuccess: (data) => queryClient.setQueryData(briefingSettingsKey, data),
  });
}

// ---------------------------------------------------------------- account

export type PasswordChangeRequest = components["schemas"]["PasswordChangeRequest"];

/** Changes the password. `meta.inlineError` skips the global toast — the form maps 401/400 itself. */
export function useChangePassword() {
  return useMutation({
    mutationFn: async (body: PasswordChangeRequest) => unwrap(await api.PATCH("/api/v1/users/me/password", { body })),
    meta: { inlineError: true },
  });
}

/** Permanently deletes the account; the caller signs out and redirects. */
export function useDeleteAccount() {
  return useMutation({
    mutationFn: async () => unwrap(await api.DELETE("/api/v1/users/me")),
  });
}

// ---------------------------------------------------------------- memory (privacy)

type MemoryPage = components["schemas"]["PaginatedListResponse_MemoryItemRead_"];
export type MemoryItem = components["schemas"]["MemoryItemRead"];

export const memoryListKey = ["memory", "list"] as const;

const MEMORY_PAGE_SIZE = 50;

export function useMemoryList() {
  return useInfiniteQuery({
    queryKey: memoryListKey,
    queryFn: async ({ pageParam }) =>
      unwrap(
        await api.GET("/api/v1/memory", {
          params: { query: { page: pageParam, items_per_page: MEMORY_PAGE_SIZE } },
        }),
      ),
    initialPageParam: 1,
    getNextPageParam: (last: MemoryPage, _all, lastPageParam: number) =>
      last.has_more ? lastPageParam + 1 : undefined,
    // Memory only changes through this screen and background extraction; the app's own deletes update
    // the cache directly, so it's treated as session-stable.
    staleTime: STALE_TIME.session,
  });
}

/** Removes one item optimistically from the list; the global mutation toast covers a failure. */
export function useDeleteMemoryItem() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async (id: string) =>
      unwrap(await api.DELETE("/api/v1/memory/{memory_id}", { params: { path: { memory_id: id } } })),
    onMutate: async (id) => {
      await queryClient.cancelQueries({ queryKey: memoryListKey });
      const previous = queryClient.getQueryData<InfiniteData<MemoryPage>>(memoryListKey);
      queryClient.setQueryData<InfiniteData<MemoryPage>>(memoryListKey, (data) =>
        data
          ? { ...data, pages: data.pages.map((page) => ({ ...page, data: page.data.filter((item) => item.id !== id) })) }
          : data,
      );
      return { previous };
    },
    onError: (_error, _id, context) => {
      if (context?.previous) queryClient.setQueryData(memoryListKey, context.previous);
    },
  });
}

/** Clears all memory; the returned count goes in the success toast and the list is re-fetched. */
export function useClearMemory() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async () => unwrap(await api.DELETE("/api/v1/memory")),
    onSuccess: ({ deleted }) => {
      queryClient.invalidateQueries({ queryKey: memoryListKey });
      // The chats went too.
      queryClient.removeQueries({ queryKey: queryKeys.conversations.list });
      queryClient.removeQueries({ queryKey: queryKeys.feed.all });
      toast.success(`Cleared ${deleted} ${deleted === 1 ? "item" : "items"} from memory`);
    },
  });
}
