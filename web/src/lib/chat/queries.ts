"use client";

import {
  useInfiniteQuery,
  useMutation,
  useQueryClient,
  type InfiniteData,
  type QueryClient,
} from "@tanstack/react-query";
import { toast } from "sonner";

import { api } from "@/lib/api/client";
import { unwrap } from "@/lib/api/errors";
import { queryKeys, STALE_TIME } from "@/lib/api/query-config";
import type { components } from "@/lib/api/schema";

/** A feed message, plus a client-only `pending` flag for the user's own un-confirmed send bubble. */
export type Message = components["schemas"]["MessageRead"] & { pending?: "sending" | "failed" };
type FeedPage = components["schemas"]["FeedPageRead"];
type Conversation = components["schemas"]["ConversationRead"];
type ConversationsPage = components["schemas"]["PaginatedListResponse_ConversationRead_"];

const FEED_PAGE_SIZE = 40;
const CONVERSATIONS_PAGE_SIZE = 30;
/** The user's own outgoing bubble before the server confirms it (design-system §7.6). */
export const PENDING_ID_PREFIX = "pending-";

export type FeedData = InfiniteData<FeedPage>;

// ---------------------------------------------------------------- queries

export function useConversations() {
  return useInfiniteQuery({
    queryKey: queryKeys.conversations.list,
    queryFn: async ({ pageParam }) =>
      unwrap(
        await api.GET("/api/v1/conversations", {
          params: { query: { page: pageParam, items_per_page: CONVERSATIONS_PAGE_SIZE } },
        }),
      ),
    initialPageParam: 1,
    getNextPageParam: (last: ConversationsPage, _all, lastParam: number) =>
      last.has_more ? lastParam + 1 : undefined,
    // Kept current by the stream's recency bumps; a brand-new conversation is pulled in on demand.
    staleTime: STALE_TIME.chatHistory,
  });
}

export function conversationsOf(data: InfiniteData<ConversationsPage> | undefined): Conversation[] {
  return data?.pages.flatMap((page) => page.data) ?? [];
}

/**
 * One conversation's history, paginated **upward** (older pages). Each page is newest-first; callers
 * render `messagesOf()`, which flattens and reverses to oldest→newest. Kept fresh by the stream
 * (`STALE_TIME.chatHistory` is `Infinity`), never re-fetched on a timer.
 */
export function useConversationMessages(conversationId: string | null) {
  return useInfiniteQuery({
    queryKey: queryKeys.feed.conversation(conversationId ?? ""),
    queryFn: async ({ pageParam }) =>
      unwrap(
        await api.GET("/api/v1/feed", {
          params: {
            query: {
              conversation_id: conversationId!,
              limit: FEED_PAGE_SIZE,
              ...(pageParam != null ? { before: pageParam } : {}),
            },
          },
        }),
      ),
    enabled: conversationId != null,
    initialPageParam: null as number | null,
    getNextPageParam: (last: FeedPage) => last.next_before ?? undefined,
    staleTime: STALE_TIME.chatHistory,
  });
}

/** The feed cache holds newest-first pages; this flattens them to oldest→newest for rendering. */
export function messagesOf(data: FeedData | undefined): Message[] {
  if (!data) return [];
  return data.pages.flatMap((page) => page.data).reverse();
}

// ---------------------------------------------------------------- feed cache helpers

/** Prepends one message to the newest page (page 0), or upserts it if its id already sits there. */
function upsertNewest(data: FeedData | undefined, message: Message): FeedData | undefined {
  if (!data || data.pages.length === 0) {
    return { pages: [{ data: [message], next_before: null }], pageParams: [null] };
  }
  const [first, ...rest] = data.pages;
  const existing = first.data.findIndex((m) => m.id === message.id);
  const next = existing === -1 ? [message, ...first.data] : first.data.map((m, i) => (i === existing ? message : m));
  return { ...data, pages: [{ ...first, data: next }, ...rest] };
}

/** True if a message with `seq` is already anywhere in the cached feed (SSE dedupe, PRD §5.1 risk). */
function hasSeq(data: FeedData | undefined, seq: number): boolean {
  return !!data?.pages.some((page) => page.data.some((m) => m.seq === seq));
}

/** Appends a stream/optimistic message to its conversation's feed; dedupes by `seq`. */
export function appendMessageToFeed(queryClient: QueryClient, message: Message): void {
  const key = queryKeys.feed.conversation(message.conversation_id);
  const current = queryClient.getQueryData<FeedData>(key);
  // A seq seen before is a repeat, unless it is a recent message coming back answered.
  const answered = message.resolved_at && current?.pages[0]?.data.some((m) => m.id === message.id);
  if (hasSeq(current, message.seq) && !answered) return;
  queryClient.setQueryData<FeedData>(key, (data) => upsertNewest(data, message));
}

function prependPending(queryClient: QueryClient, conversationId: string, message: Message): void {
  queryClient.setQueryData<FeedData>(queryKeys.feed.conversation(conversationId), (data) =>
    upsertNewest(data, message),
  );
}

/** Replaces the optimistic bubble (`tempId`) with the server's stored message; dedupes by seq. */
function confirmPending(queryClient: QueryClient, conversationId: string, tempId: string, saved: Message): void {
  const key = queryKeys.feed.conversation(conversationId);
  queryClient.setQueryData<FeedData>(key, (data) => {
    if (!data) return data;
    const withoutTemp = {
      ...data,
      pages: data.pages.map((page) => ({ ...page, data: page.data.filter((m) => m.id !== tempId) })),
    };
    return hasSeq(withoutTemp, saved.seq) ? withoutTemp : upsertNewest(withoutTemp, saved);
  });
}

function setPendingStatus(
  queryClient: QueryClient,
  conversationId: string,
  tempId: string,
  pending: Message["pending"],
): void {
  queryClient.setQueryData<FeedData>(queryKeys.feed.conversation(conversationId), (data) =>
    data
      ? {
          ...data,
          pages: data.pages.map((page) => ({
            ...page,
            data: page.data.map((m) => (m.id === tempId ? { ...m, pending } : m)),
          })),
        }
      : data,
  );
}

/** Moves a conversation to the front of the list with a fresh activity time; unknown → refetch. */
export function bumpConversation(queryClient: QueryClient, conversationId: string, at: string): void {
  let found = false;
  queryClient.setQueryData<InfiniteData<ConversationsPage>>(queryKeys.conversations.list, (data) => {
    if (!data) return data;
    const all = data.pages.flatMap((page) => page.data);
    const target = all.find((c) => c.id === conversationId);
    if (!target) return data;
    found = true;
    const reordered = [{ ...target, last_activity_at: at }, ...all.filter((c) => c.id !== conversationId)];
    // Keep the page shape; rewrite the first page's data, drop the rest (they re-paginate as needed).
    return { ...data, pages: [{ ...data.pages[0], data: reordered }], pageParams: [data.pageParams[0]] };
  });
  if (!found) queryClient.invalidateQueries({ queryKey: queryKeys.conversations.list });
}

// ---------------------------------------------------------------- mutations

const sendKey = ["chat", "send"] as const;

/**
 * Posts a user turn. Optimistic: the user bubble shows immediately (70% opacity until confirmed,
 * design-system §7.6). The assistant reply arrives over SSE, not in this response (PRD §5.1.4). A
 * failed send keeps the bubble marked "Not sent" (the composer keeps the text) and `retrySend`
 * resends it. Pauses while offline (TanStack's default networkMode) → "Waiting to send".
 */
export function useSendMessage(conversationId: string) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationKey: sendKey,
    mutationFn: async ({ content }: { content: string; tempId: string }) =>
      unwrap(
        await api.POST("/api/v1/conversations/{conversation_id}/messages", {
          params: { path: { conversation_id: conversationId } },
          body: { content },
        }),
      ),
    onMutate: async ({ content, tempId }) => {
      const key = queryKeys.feed.conversation(conversationId);
      await queryClient.cancelQueries({ queryKey: key });
      prependPending(queryClient, conversationId, {
        id: tempId,
        seq: Number.MAX_SAFE_INTEGER,
        conversation_id: conversationId,
        role: "user",
        type: "text",
        channel: "in_app",
        content,
        created_at: new Date().toISOString(),
        pending: "sending",
      });
    },
    onSuccess: (saved, { tempId }) => {
      confirmPending(queryClient, conversationId, tempId, saved);
      bumpConversation(queryClient, conversationId, saved.created_at);
    },
    onError: (_error, { tempId }) => setPendingStatus(queryClient, conversationId, tempId, "failed"),
  });
}

export function useCreateConversation() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async (title?: string) =>
      unwrap(await api.POST("/api/v1/conversations", { body: { title: title ?? null } })),
    onSuccess: (conversation) => {
      queryClient.setQueryData<InfiniteData<ConversationsPage>>(queryKeys.conversations.list, (data) =>
        data
          ? { ...data, pages: data.pages.map((page, i) => (i === 0 ? { ...page, data: [conversation, ...page.data] } : page)) }
          : data,
      );
    },
  });
}

export function useRenameConversation() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async ({ id, title }: { id: string; title: string }) =>
      unwrap(
        await api.PATCH("/api/v1/conversations/{conversation_id}", {
          params: { path: { conversation_id: id } },
          body: { title },
        }),
      ),
    onSuccess: (conversation) => {
      queryClient.setQueryData<InfiniteData<ConversationsPage>>(queryKeys.conversations.list, (data) =>
        data
          ? {
              ...data,
              pages: data.pages.map((page) => ({
                ...page,
                data: page.data.map((c) => (c.id === conversation.id ? conversation : c)),
              })),
            }
          : data,
      );
    },
  });
}

/** Permanently deletes a conversation; its row and cached messages go once the server confirms. */
export function useDeleteConversation() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async (id: string) => {
      const { response } = await api.DELETE("/api/v1/conversations/{conversation_id}", {
        params: { path: { conversation_id: id } },
      });
      if (!response.ok) throw new Error("delete failed");
    },
    onSuccess: (_result, id) => {
      queryClient.setQueryData<InfiniteData<ConversationsPage>>(queryKeys.conversations.list, (data) =>
        data
          ? { ...data, pages: data.pages.map((page) => ({ ...page, data: page.data.filter((c) => c.id !== id) })) }
          : data,
      );
      queryClient.removeQueries({ queryKey: queryKeys.feed.conversation(id) });
    },
    onError: () => toast.error("Couldn't delete the conversation. Try again."),
  });
}
