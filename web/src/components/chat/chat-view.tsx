"use client";

import { ArrowLeftIcon, MessageCircleIcon } from "lucide-react";
import { useSearchParams } from "next/navigation";
import { useState } from "react";

import { EmptyState } from "@/components/empty-state";
import { Skeleton } from "@/components/ui/skeleton";
import { useTimeZone } from "@/lib/auth/use-session";
import type { components } from "@/lib/api/schema";
import { conversationsOf, useConversations, useCreateConversation } from "@/lib/chat/queries";
import { useChatStream } from "@/lib/chat/stream";
import { todayIn } from "@/lib/format/date";
import { useMediaQuery } from "@/lib/use-media-query";
import { useSearchNavigate } from "@/lib/use-search-state";
import { ChatFeed } from "./chat-feed";
import { ChatSystemNotice } from "./chat-system-notice";
import { Composer } from "./composer";
import { ConversationList } from "./conversation-list";
import { ReconnectingBanner } from "./reconnecting-banner";

type Conversation = components["schemas"]["ConversationRead"];

/** The most recent conversation, preferring today's briefing thread (design-system §7.1). */
function defaultConversationId(conversations: Conversation[], timeZone: string): string | null {
  if (conversations.length === 0) return null;
  const today = todayIn(timeZone);
  const briefing = conversations.find((c) => c.kind === "daily_briefing" && c.briefing_date === today);
  return (briefing ?? conversations[0]).id ?? null;
}

/** The `/chat` home screen: a conversation list and the selected thread, with the one live stream. */
export function ChatView() {
  const timeZone = useTimeZone();
  const desktop = useMediaQuery("(min-width: 768px)");
  const conversationsQuery = useConversations();
  const conversations = conversationsOf(conversationsQuery.data);
  const navigate = useSearchNavigate();
  const urlId = useSearchParams().get("c");
  const createConversation = useCreateConversation();
  const { reconnecting, liveIds, thinkingSteps } = useChatStream({ enabled: true });
  // A first message typed with no conversation yet: held until the fresh thread mounts, then sent.
  const [firstMessage, setFirstMessage] = useState<string | null>(null);

  // Desktop auto-selects the most recent thread; mobile stays on the list until one is tapped.
  const activeId = urlId ?? (desktop ? defaultConversationId(conversations, timeZone) : null);
  const select = (id: string) => navigate({ c: id }, "replace");

  const newConversation = () =>
    createConversation.mutate(undefined, { onSuccess: (conversation) => conversation.id && select(conversation.id) });

  const startFirst = (content: string) => {
    setFirstMessage(content);
    createConversation.mutate(undefined, { onSuccess: (conversation) => conversation.id && select(conversation.id) });
  };

  if (conversationsQuery.isLoading) {
    return (
      <div className="flex min-h-0 flex-1 gap-4 p-4">
        <Skeleton className="hidden h-full w-72 rounded-lg md:block" />
        <Skeleton className="h-full flex-1 rounded-lg" />
      </div>
    );
  }

  const list = (
    <ConversationList
      conversations={conversations}
      selectedId={activeId}
      onSelect={select}
      onNew={newConversation}
      onDeleted={(id) => id === urlId && navigate({ c: null }, "replace")}
      creating={createConversation.isPending}
    />
  );

  const thread = activeId ? (
    <div className="flex min-h-0 flex-1 flex-col">
      {!desktop && (
        <button
          type="button"
          onClick={() => navigate({ c: null }, "replace")}
          className="flex items-center gap-1 px-4 py-2 text-sm font-medium text-ink-2"
        >
          <ArrowLeftIcon aria-hidden className="size-4" />
          Conversations
        </button>
      )}
      <div className="px-4 pt-2">
        <ChatSystemNotice />
      </div>
      <ChatFeed
        key={activeId}
        conversationId={activeId}
        liveIds={liveIds}
        steps={thinkingSteps.get(activeId) ?? []}
        initialMessage={firstMessage}
        onInitialSent={() => setFirstMessage(null)}
      />
    </div>
  ) : (
    <div className="flex min-h-0 flex-1 flex-col">
      <div className="flex flex-1 items-center justify-center">
        <EmptyState icon={MessageCircleIcon} title="Nothing yet.">
          Your briefings and questions will show up here. You can also just start typing.
        </EmptyState>
      </div>
      <div className="mx-auto w-full max-w-[42rem] px-4 pb-4">
        <Composer onSend={startFirst} />
      </div>
    </div>
  );

  return (
    <div className="flex min-h-0 flex-1 flex-col">
      <ReconnectingBanner visible={reconnecting} />
      {desktop ? (
        <div className="flex min-h-0 flex-1">
          <aside className="w-72 shrink-0 border-r border-border">{list}</aside>
          {thread}
        </div>
      ) : (
        <div className="flex min-h-0 flex-1 flex-col">{activeId ? thread : list}</div>
      )}
    </div>
  );
}
