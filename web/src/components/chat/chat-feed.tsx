"use client";

import { useVirtualizer } from "@tanstack/react-virtual";
import { ArrowDownIcon, MessageCircleIcon } from "lucide-react";
import { useEffect, useLayoutEffect, useRef, useState } from "react";

import { EmptyState } from "@/components/empty-state";
import { useTimeZone } from "@/lib/auth/use-session";
import { continuesGroup } from "@/lib/chat/format";
import { messagesOf, useConversationMessages, useSendMessage, type Message, PENDING_ID_PREFIX } from "@/lib/chat/queries";
import { Composer } from "./composer";
import { FeedSkeleton } from "./feed-skeleton";
import { MessageItem } from "./message-list";

const STICK_THRESHOLD_PX = 120;
/** First-paint row height; real heights replace it via `measureElement` (variable bubbles/cards/pills). */
const ESTIMATED_ROW_PX = 72;

type ChatFeedProps = {
  conversationId: string;
  liveIds: Set<string>;
  /** Live action-trace lines for this conversation while the agent runs (the "thinking" steps). */
  steps?: string[];
  /** A message typed before this (brand-new) thread existed, to post once it mounts. */
  initialMessage?: string | null;
  onInitialSent?: () => void;
};

/**
 * One conversation's thread: upward-paginated history, a virtualized message list, and the composer.
 *
 * Only the visible rows mount (`@tanstack/react-virtual`). The subtle scroll behaviour is delegated
 * to the virtualizer: `anchorTo: "end"` keeps the first visible message pinned when older pages
 * prepend and stays glued to the newest row as heights are measured; `scrollEndThreshold` is the
 * "near the bottom" window for sticking and the jump pill (design-system §7.1).
 */
export function ChatFeed({ conversationId, liveIds, steps = [], initialMessage, onInitialSent }: ChatFeedProps) {
  const timeZone = useTimeZone();
  const query = useConversationMessages(conversationId);
  const send = useSendMessage(conversationId);
  const messages = messagesOf(query.data);

  // The assistant reply runs as a background job (often ~15s, sometimes much longer), so between
  // sending and the reply landing over SSE there's nothing on screen. Show a "thinking" indicator
  // for that gap: set on send, cleared when a non-user turn arrives (the reply) or the send fails.
  const [awaitingReply, setAwaitingReply] = useState(false);

  const sendMessage = (content: string) => {
    send.mutate({ content, tempId: `${PENDING_ID_PREFIX}${crypto.randomUUID()}` });
    setAwaitingReply(true);
  };

  const lastMessage = messages[messages.length - 1];
  const lastFailed = lastMessage?.pending === "failed";
  useEffect(() => {
    if (!lastMessage) return;
    // The reply (assistant/interrupt/briefing turn) landed, or the user's send failed — stop waiting.
    if (lastMessage.role !== "user" || lastFailed) setAwaitingReply(false);
  }, [lastMessage, lastFailed]);

  // Safety net: never spin forever if the reply job dies silently — clear at the backend read-timeout
  // ceiling (240s). shortcut: a real failure signal over SSE would be better than a timer.
  useEffect(() => {
    if (!awaitingReply) return;
    const timer = setTimeout(() => setAwaitingReply(false), 240_000);
    return () => clearTimeout(timer);
  }, [awaitingReply]);

  // Post the pre-thread first message exactly once, when the new conversation mounts.
  const initialSent = useRef(false);
  useEffect(() => {
    if (initialMessage && !initialSent.current) {
      initialSent.current = true;
      sendMessage(initialMessage);
      onInitialSent?.();
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [initialMessage]);

  const scrollRef = useRef<HTMLDivElement>(null);
  const prevLastId = useRef<string | null>(null);
  const [showJump, setShowJump] = useState(false);

  const virtualizer = useVirtualizer({
    count: messages.length,
    getScrollElement: () => scrollRef.current,
    estimateSize: () => ESTIMATED_ROW_PX,
    // Stable keys so measurements and the anchor survive older pages prepending (ids shift indices).
    getItemKey: (index) => messages[index].id,
    anchorTo: "end",
    scrollEndThreshold: STICK_THRESHOLD_PX,
    paddingStart: 16,
    paddingEnd: 16,
    gap: 12,
    overscan: 8,
  });

  // New message at the bottom: stick only if the user is already near the bottom (own/user turns
  // always stick), else offer a pill. The viewport is glued to the end by the virtualizer.
  useLayoutEffect(() => {
    const last = messages[messages.length - 1];
    if (!last || last.id === prevLastId.current) return;
    const ownOrNear = last.id.startsWith(PENDING_ID_PREFIX) || last.role === "user" || virtualizer.isAtEnd();
    prevLastId.current = last.id;
    if (ownOrNear) {
      virtualizer.scrollToEnd();
      setShowJump(false);
    } else {
      // Defer the pill out of the effect body (react-hooks/set-state-in-effect).
      requestAnimationFrame(() => setShowJump(true));
    }
  }, [messages, virtualizer]);

  // Land at the bottom once the conversation's first page has loaded (ChatFeed remounts per thread,
  // so this also covers switching conversations).
  useLayoutEffect(() => {
    if (!query.isLoading && messages.length > 0) virtualizer.scrollToEnd();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [query.isLoading]);

  const onScroll = () => {
    const el = scrollRef.current;
    if (!el) return;
    if (el.scrollTop < STICK_THRESHOLD_PX && query.hasNextPage && !query.isFetchingNextPage) {
      query.fetchNextPage();
    }
    if (virtualizer.isAtEnd()) setShowJump(false);
  };

  const scrollToBottom = () => {
    virtualizer.scrollToEnd();
    setShowJump(false);
  };

  const retry = (message: Message) => send.mutate({ content: message.content, tempId: message.id });

  return (
    // min-h-0 flex-1 (not h-full): fill the space left in the thread column after the mobile
    // back-button and system-notice, so the composer stays above the fixed bottom nav instead of
    // overflowing behind it. h-full ignored those siblings and pushed the composer off-screen.
    <div className="relative flex min-h-0 flex-1 flex-col">
      <div ref={scrollRef} onScroll={onScroll} className="relative flex-1 overflow-y-auto">
        {/* Older-page spinner, overlaid so it doesn't shift the virtual coordinate space. */}
        {query.isFetchingNextPage && (
          <div className="pointer-events-none absolute inset-x-0 top-0 z-10 mx-auto w-full max-w-[42rem] px-4 py-4">
            <FeedSkeleton rows={1} />
          </div>
        )}
        <div className="mx-auto w-full max-w-[42rem] px-4">
          {query.isLoading ? (
            <div className="py-4">
              <FeedSkeleton rows={3} />
            </div>
          ) : messages.length === 0 ? (
            <div className="py-4">
              <EmptyState icon={MessageCircleIcon} title="Nothing yet.">
                Your briefings and questions will show up here. You can also just start typing.
              </EmptyState>
            </div>
          ) : (
            <div
              role="log"
              aria-live="polite"
              className="relative w-full"
              style={{ height: virtualizer.getTotalSize() }}
            >
              {virtualizer.getVirtualItems().map((item) => {
                const message = messages[item.index];
                return (
                  <div
                    key={item.key}
                    data-index={item.index}
                    ref={virtualizer.measureElement}
                    className="absolute left-0 top-0 w-full"
                    style={{ transform: `translateY(${item.start}px)` }}
                  >
                    <MessageItem
                      message={message}
                      timeZone={timeZone}
                      grouped={continuesGroup(message, messages[item.index - 1])}
                      live={liveIds?.has(message.id)}
                      onRetry={retry}
                    />
                  </div>
                );
              })}
            </div>
          )}
        </div>
      </div>
      <div className="relative mx-auto w-full max-w-[42rem] px-4 pb-4">
        {showJump && (
          <button
            type="button"
            onClick={scrollToBottom}
            className="absolute -top-12 left-1/2 flex -translate-x-1/2 items-center gap-1 rounded-full border border-border bg-surface px-3 py-1.5 text-sm font-medium text-ink shadow-2"
          >
            <ArrowDownIcon aria-hidden className="size-4" />
            New message
          </button>
        )}
        {awaitingReply && <ThinkingIndicator steps={steps} />}
        <Composer onSend={sendMessage} />
      </div>
    </div>
  );
}

/**
 * The "MyPA is thinking" indicator shown while the reply job runs. With no action-trace steps yet
 * (plain chat, or the first model turn) it's a three-dot typing bubble; once steps arrive over SSE
 * it becomes the live trace — earlier actions settled, the latest one still working.
 */
function ThinkingIndicator({ steps }: { steps: string[] }) {
  if (steps.length === 0) {
    return (
      <div
        role="status"
        aria-label="MyPA is thinking"
        className="mb-2 flex w-fit items-center gap-1.5 rounded-lg rounded-bl-sm bg-muted px-3.5 py-3"
      >
        <span className="size-1.5 rounded-full bg-ink-3 motion-safe:animate-bounce [animation-delay:-0.3s]" />
        <span className="size-1.5 rounded-full bg-ink-3 motion-safe:animate-bounce [animation-delay:-0.15s]" />
        <span className="size-1.5 rounded-full bg-ink-3 motion-safe:animate-bounce" />
      </div>
    );
  }
  return (
    <div
      role="status"
      aria-label="MyPA is thinking"
      aria-live="polite"
      className="mb-2 flex w-fit flex-col gap-1.5 rounded-lg rounded-bl-sm bg-muted px-3.5 py-3"
    >
      {steps.map((text, i) => {
        const current = i === steps.length - 1;
        return (
          <div key={i} className="flex items-center gap-2 text-sm">
            {current ? (
              <span className="size-1.5 shrink-0 rounded-full bg-ink-3 motion-safe:animate-bounce" />
            ) : (
              <span className="size-1.5 shrink-0 rounded-full bg-ink-3/40" />
            )}
            <span className={current ? "text-ink-2" : "text-ink-3"}>{text}</span>
          </div>
        );
      })}
    </div>
  );
}
