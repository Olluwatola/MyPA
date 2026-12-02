"use client";

import { useMutation, useQueryClient, type InfiniteData } from "@tanstack/react-query";
import { toast } from "sonner";

import { api } from "@/lib/api/client";
import { unwrap } from "@/lib/api/errors";
import { queryKeys } from "@/lib/api/query-config";
import type { components } from "@/lib/api/schema";

type FeedResponseCreate = components["schemas"]["FeedResponseCreate"];
type FeedResponseRead = components["schemas"]["FeedResponseRead"];
type Message = components["schemas"]["MessageRead"];
type FeedPage = components["schemas"]["FeedPageRead"];

/**
 * Answers a 1.11 interrupt message (single or multi-select) via the shared feed-response endpoint.
 * There is no in-app feed query to invalidate yet (that lands with the SSE feed in F1.3), so the
 * card shows its own answered state from `isSuccess`.
 */
export function useAnswerInterrupt(messageId: string) {
  return useMutation({
    mutationFn: async (body: FeedResponseCreate): Promise<FeedResponseRead> =>
      unwrap(
        await api.POST("/api/v1/feed/{message_id}/response", {
          params: { path: { message_id: messageId } },
          body,
        }),
      ),
    onError: () => toast.error("Couldn't send your answer. Please try again."),
  });
}

/** Patches `message` wherever it sits in a conversation's feed cache. */
function patchFeedMessage(
  queryClient: ReturnType<typeof useQueryClient>,
  conversationId: string,
  messageId: string,
  change: (message: Message) => Message,
) {
  queryClient.setQueryData<InfiniteData<FeedPage>>(queryKeys.feed.conversation(conversationId), (data) =>
    data
      ? {
          ...data,
          pages: data.pages.map((page) => ({
            ...page,
            data: page.data.map((message) => (message.id === messageId ? change(message) : message)),
          })),
        }
      : data,
  );
}

/**
 * Answers a briefing/interrupt and patches the hosting conversation's feed cache: the message is
 * marked resolved at once (the renderer then shows the recorded answer as a user bubble and retires
 * the pills), and the server's copy replaces it on success. This is the `useAnswerFeedMessage` that
 * the interrupt-card's `shortcut:` ("invalidation lands with the SSE feed in F1.3") is cashed into.
 */
export function useAnswerFeedMessage(messageId: string, conversationId: string) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async (body: FeedResponseCreate): Promise<FeedResponseRead> =>
      unwrap(
        await api.POST("/api/v1/feed/{message_id}/response", {
          params: { path: { message_id: messageId } },
          body,
        }),
      ),
    onMutate: async (body) => {
      const key = queryKeys.feed.conversation(conversationId);
      await queryClient.cancelQueries({ queryKey: key });
      const previous = queryClient.getQueryData<InfiniteData<FeedPage>>(key);
      patchFeedMessage(queryClient, conversationId, messageId, (message) => ({
        ...message,
        resolved_at: new Date().toISOString(),
        resolved_option_id: body.option_id ?? null,
        resolved_option_ids: body.option_ids ?? null,
        resolved_text: body.text ?? null,
      }));
      return { previous };
    },
    onError: (_error, _body, context) => {
      if (context?.previous) {
        queryClient.setQueryData(queryKeys.feed.conversation(conversationId), context.previous);
      }
      toast.error("Couldn't send your answer. Please try again.");
    },
    // The backend is the source of truth for resolution state (PRD §5.1.2); its copy wins.
    onSuccess: (result) => patchFeedMessage(queryClient, conversationId, messageId, () => result.message),
  });
}
