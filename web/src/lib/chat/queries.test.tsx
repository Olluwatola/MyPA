import { QueryClient, type InfiniteData } from "@tanstack/react-query";
import { describe, expect, it } from "vitest";

import { queryKeys } from "@/lib/api/query-config";
import type { components } from "@/lib/api/schema";
import { makeConversation, makeMessage } from "@/test/chat-server";
import { appendMessageToFeed, bumpConversation, messagesOf, type Message } from "./queries";

type FeedPage = components["schemas"]["FeedPageRead"];

function feedData(pages: Message[][]): InfiniteData<FeedPage> {
  return {
    pages: pages.map((data) => ({ data, next_before: null })),
    pageParams: pages.map(() => null),
  };
}

describe("messagesOf", () => {
  it("flattens newest-first pages into oldest→newest order", () => {
    const m3 = makeMessage({ seq: 3 });
    const m2 = makeMessage({ seq: 2 });
    const m1 = makeMessage({ seq: 1 });
    // Page 0 is the newest batch (desc); page 1 is the older batch (desc).
    const data = feedData([[m3, m2], [m1]]);
    expect(messagesOf(data).map((m) => m.seq)).toEqual([1, 2, 3]);
  });

  it("is empty for no data", () => {
    expect(messagesOf(undefined)).toEqual([]);
  });
});

describe("appendMessageToFeed", () => {
  it("prepends a new message to the newest page and dedupes by seq", () => {
    const queryClient = new QueryClient();
    const existing = makeMessage({ seq: 5, conversation_id: "c1" });
    queryClient.setQueryData(queryKeys.feed.conversation("c1"), feedData([[existing]]));

    const live = makeMessage({ seq: 6, conversation_id: "c1" });
    appendMessageToFeed(queryClient, live);
    appendMessageToFeed(queryClient, { ...live, id: "duplicate" }); // same seq → ignored

    const stored = queryClient.getQueryData<InfiniteData<FeedPage>>(queryKeys.feed.conversation("c1"));
    expect(messagesOf(stored).map((m) => m.seq)).toEqual([5, 6]);
  });

  it("seeds a feed that wasn't cached yet", () => {
    const queryClient = new QueryClient();
    const live = makeMessage({ seq: 1, conversation_id: "c9" });
    appendMessageToFeed(queryClient, live);
    const stored = queryClient.getQueryData<InfiniteData<FeedPage>>(queryKeys.feed.conversation("c9"));
    expect(messagesOf(stored)).toHaveLength(1);
  });
});

describe("bumpConversation", () => {
  it("moves a conversation to the front with a fresh activity time", () => {
    const queryClient = new QueryClient();
    const a = makeConversation({ id: "a", last_activity_at: "2026-12-01T09:00:00Z" });
    const b = makeConversation({ id: "b", last_activity_at: "2026-12-01T10:00:00Z" });
    queryClient.setQueryData(queryKeys.conversations.list, {
      pages: [{ data: [b, a], total_count: 2, has_more: false, page: 1, items_per_page: 30 }],
      pageParams: [1],
    });

    bumpConversation(queryClient, "a", "2026-12-01T11:00:00Z");
    const stored = queryClient.getQueryData<InfiniteData<components["schemas"]["PaginatedListResponse_ConversationRead_"]>>(
      queryKeys.conversations.list,
    );
    expect(stored?.pages[0].data.map((c) => c.id)).toEqual(["a", "b"]);
    expect(stored?.pages[0].data[0].last_activity_at).toBe("2026-12-01T11:00:00Z");
  });
});
