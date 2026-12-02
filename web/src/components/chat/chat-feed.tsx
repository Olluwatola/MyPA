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
export function ChatFeed({ conversationId, liveIds, initialMessage, onInitialSent }: ChatFeedProps) {
  const timeZone = useTimeZone();
  const query = useConversationMessages(conversationId);
  const send = useSendMessage(conversationId);
  const messages = messagesOf(query.data);

  const sendMessage = (content: string) =>
    send.mutate({ content, tempId: `${PENDING_ID_PREFIX}${crypto.randomUUID()}` });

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
    <div className="relative flex h-full flex-col">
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
        <Composer onSend={sendMessage} />
      </div>
    </div>
  );
}
