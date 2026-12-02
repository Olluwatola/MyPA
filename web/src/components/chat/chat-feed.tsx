"use client";

import { ArrowDownIcon, MessageCircleIcon } from "lucide-react";
import { useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";

import { EmptyState } from "@/components/empty-state";
import { useTimeZone } from "@/lib/auth/use-session";
import { messagesOf, useConversationMessages, useSendMessage, type Message, PENDING_ID_PREFIX } from "@/lib/chat/queries";
import { Composer } from "./composer";
import { FeedSkeleton } from "./feed-skeleton";
import { MessageList } from "./message-list";

const STICK_THRESHOLD_PX = 120;

type ChatFeedProps = {
  conversationId: string;
  liveIds: Set<string>;
  /** A message typed before this (brand-new) thread existed, to post once it mounts. */
  initialMessage?: string | null;
  onInitialSent?: () => void;
};

/**
 * One conversation's thread: upward-paginated history, the message list, and the composer.
 *
 * shortcut: windowed `useInfiniteQuery` (every loaded page stays mounted), not true virtualization —
 * fine at Phase-1 volume. Upgrade to a virtual list (e.g. @tanstack/virtual) if threads grow large.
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
  const prevHeight = useRef(0);
  const prevLastId = useRef<string | null>(null);
  const [showJump, setShowJump] = useState(false);

  const nearBottom = () => {
    const el = scrollRef.current;
    if (!el) return true;
    return el.scrollHeight - el.scrollTop - el.clientHeight < STICK_THRESHOLD_PX;
  };

  // DOM-only (no state) so it's safe to call from layout effects without cascading renders.
  const jumpDom = useCallback(() => {
    const el = scrollRef.current;
    if (el) el.scrollTop = el.scrollHeight;
  }, []);

  const scrollToBottom = () => {
    jumpDom();
    setShowJump(false);
  };

  // New message at the bottom: stick only if the user is already near the bottom, else offer a pill.
  useLayoutEffect(() => {
    const last = messages[messages.length - 1];
    if (!last || last.id === prevLastId.current) return;
    const ownOrNear = last.id.startsWith(PENDING_ID_PREFIX) || last.role === "user" || nearBottom();
    prevLastId.current = last.id;
    if (ownOrNear) jumpDom();
    // Defer the pill out of the effect body (react-hooks/set-state-in-effect).
    else requestAnimationFrame(() => setShowJump(true));
  }, [messages, jumpDom]);

  // Prepending older pages must not jump the viewport: keep the first visible message in place.
  useLayoutEffect(() => {
    const el = scrollRef.current;
    if (!el) return;
    if (prevHeight.current && el.scrollHeight > prevHeight.current && el.scrollTop < STICK_THRESHOLD_PX) {
      el.scrollTop += el.scrollHeight - prevHeight.current;
    }
    prevHeight.current = el.scrollHeight;
  }, [messages]);

  const onScroll = () => {
    const el = scrollRef.current;
    if (!el) return;
    if (el.scrollTop < STICK_THRESHOLD_PX && query.hasNextPage && !query.isFetchingNextPage) {
      query.fetchNextPage();
    }
    if (nearBottom()) setShowJump(false);
  };

  useLayoutEffect(() => {
    // Land at the bottom once the conversation's first page has loaded (DOM write only).
    if (!query.isLoading) jumpDom();
  }, [query.isLoading, conversationId, jumpDom]);

  const retry = (message: Message) => send.mutate({ content: message.content, tempId: message.id });

  return (
    <div className="relative flex h-full flex-col">
      <div ref={scrollRef} onScroll={onScroll} className="flex-1 overflow-y-auto">
        <div className="mx-auto flex w-full max-w-[42rem] flex-col gap-3 px-4 py-4">
          {query.isFetchingNextPage && <FeedSkeleton rows={1} />}
          {query.isLoading ? (
            <FeedSkeleton rows={3} />
          ) : messages.length === 0 ? (
            <EmptyState icon={MessageCircleIcon} title="Nothing yet.">
              Your briefings and questions will show up here. You can also just start typing.
            </EmptyState>
          ) : (
            <MessageList messages={messages} timeZone={timeZone} liveIds={liveIds} onRetry={retry} />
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
