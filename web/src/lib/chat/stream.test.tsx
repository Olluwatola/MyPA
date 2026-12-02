import { QueryClientProvider, type InfiniteData } from "@tanstack/react-query";
import { act, renderHook, waitFor } from "@testing-library/react";
import type { ReactNode } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { makeQueryClient, queryKeys } from "@/lib/api/query-config";
import { setAccessToken } from "@/lib/auth/session";
import type { components } from "@/lib/api/schema";
import { makeMessage, serveChat } from "@/test/chat-server";
import { messagesOf, useSendMessage, type Message } from "./queries";
import { RECONNECT_BANNER_DELAY_MS, useChatStream, type EventSourceLike, type StreamEvent } from "./stream";

type FeedPage = components["schemas"]["FeedPageRead"];

class FakeEventSource implements EventSourceLike {
  readyState = 1; // OPEN
  onopen: (() => void) | null = null;
  onmessage: ((event: StreamEvent) => void) | null = null;
  onerror: (() => void) | null = null;
  closed = false;
  constructor(public url: string) {}
  close() {
    this.closed = true;
    this.readyState = 2;
  }
  emit(message: Message) {
    this.onmessage?.({ data: JSON.stringify(message), lastEventId: String(message.seq) });
  }
  /** Signal an error; `fatal` means the browser gave up (readyState CLOSED). */
  fail(fatal: boolean) {
    if (fatal) this.readyState = 2;
    this.onerror?.();
  }
}

function setup() {
  const queryClient = makeQueryClient();
  const sources: FakeEventSource[] = [];
  const factory = (url: string) => {
    const source = new FakeEventSource(url);
    sources.push(source);
    return source;
  };
  const wrapper = ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={queryClient}>{children}</QueryClientProvider>
  );
  return { queryClient, sources, factory, wrapper };
}

const feedOf = (queryClient: ReturnType<typeof makeQueryClient>, id: string) =>
  messagesOf(queryClient.getQueryData<InfiniteData<FeedPage>>(queryKeys.feed.conversation(id)));

beforeEach(() => setAccessToken("access-1"));
afterEach(() => vi.useRealTimers());

describe("useChatStream", () => {
  it("routes each event into its conversation's feed cache and dedupes by seq", () => {
    const { queryClient, sources, factory, wrapper } = setup();
    renderHook(() => useChatStream({ enabled: true, eventSourceFactory: factory }), { wrapper });

    act(() => sources[0].emit(makeMessage({ seq: 1, conversation_id: "c1", content: "one" })));
    act(() => sources[0].emit(makeMessage({ seq: 2, conversation_id: "c2", content: "two" })));
    act(() => sources[0].emit(makeMessage({ seq: 1, conversation_id: "c1", content: "dup", id: "other" })));

    expect(feedOf(queryClient, "c1").map((m) => m.content)).toEqual(["one"]);
    expect(feedOf(queryClient, "c2").map((m) => m.content)).toEqual(["two"]);
  });

  it("opens with the in-memory token as a query param", () => {
    const { sources, factory, wrapper } = setup();
    renderHook(() => useChatStream({ enabled: true, eventSourceFactory: factory }), { wrapper });
    expect(sources[0].url).toContain("token=access-1");
  });

  it("shows the reconnecting banner only after 3s down, and clears it on reopen", () => {
    vi.useFakeTimers();
    const { sources, factory, wrapper } = setup();
    const { result } = renderHook(() => useChatStream({ enabled: true, eventSourceFactory: factory }), { wrapper });

    act(() => sources[0].fail(false));
    expect(result.current.reconnecting).toBe(false);
    act(() => vi.advanceTimersByTime(RECONNECT_BANNER_DELAY_MS));
    expect(result.current.reconnecting).toBe(true);

    act(() => sources[0].onopen?.());
    expect(result.current.reconnecting).toBe(false);
  });

  it("refreshes the token and reopens when the stream closes (an unseen 401)", async () => {
    serveChat();
    setAccessToken("expired");
    const { sources, factory, wrapper } = setup();
    renderHook(() => useChatStream({ enabled: true, eventSourceFactory: factory }), { wrapper });

    act(() => sources[0].fail(true)); // CLOSED → refresh + reopen
    await waitFor(() => expect(sources.length).toBe(2));
    expect(sources[1].url).toContain("token=fresh-token");
  });

  it("marks live assistant messages so they animate in", () => {
    const { sources, factory, wrapper } = setup();
    const { result } = renderHook(() => useChatStream({ enabled: true, eventSourceFactory: factory }), { wrapper });
    act(() => sources[0].emit(makeMessage({ seq: 1, conversation_id: "c1", role: "assistant", id: "live-1" })));
    expect(result.current.liveIds.has("live-1")).toBe(true);
  });
});

describe("optimistic send vs SSE echo", () => {
  it("replaces the optimistic bubble with the server message, and the echo doesn't duplicate it", async () => {
    serveChat();
    const { queryClient, sources, factory, wrapper } = setup();
    const { result } = renderHook(
      () => ({
        stream: useChatStream({ enabled: true, eventSourceFactory: factory }),
        send: useSendMessage("c1"),
      }),
      { wrapper },
    );

    await act(async () => {
      await result.current.send.mutateAsync({ content: "hi there", tempId: "pending-x" });
    });

    // The stored user message took the optimistic bubble's place (no leftover pending-x).
    const stored = feedOf(queryClient, "c1");
    expect(stored).toHaveLength(1);
    expect(stored[0].id).not.toBe("pending-x");
    const savedSeq = stored[0].seq;

    // Fb publishes the user turn over SSE too; the same seq must not double it.
    act(() => sources[0].emit({ ...(stored[0] as Message), content: "hi there (echo)" }));
    const after = feedOf(queryClient, "c1");
    expect(after).toHaveLength(1);
    expect(after[0].seq).toBe(savedSeq);
  });
});
