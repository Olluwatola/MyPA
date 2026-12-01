"use client";

import { useMutation } from "@tanstack/react-query";
import { toast } from "sonner";

import { api } from "@/lib/api/client";
import { unwrap } from "@/lib/api/errors";
import type { components } from "@/lib/api/schema";

type FeedResponseCreate = components["schemas"]["FeedResponseCreate"];
type FeedResponseRead = components["schemas"]["FeedResponseRead"];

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
