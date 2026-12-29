"use client";

import { BrainIcon, CoffeeIcon, FeatherIcon, HeadphonesIcon, type LucideIcon } from "lucide-react";

import type { components } from "@/lib/api/schema";
import { continuesGroup } from "@/lib/chat/format";
import type { Message } from "@/lib/chat/queries";
import { BriefingCard } from "./briefing-card";
import { ChatBubble } from "./chat-bubble";
import { OptionPills } from "./option-pills";
import { ResolvedAnswer } from "./resolved-answer";

type InterruptPayload = components["schemas"]["InterruptPayload"];

const SCOURING_ICONS: LucideIcon[] = [BrainIcon, FeatherIcon, HeadphonesIcon];

type MessageListProps = {
  messages: Message[];
  timeZone: string;
  /** Ids that arrived live over SSE since mount — these animate in (§6.2). */
  liveIds?: Set<string>;
  onRetry?: (message: Message) => void;
};

export function MessageList({ messages, timeZone, liveIds, onRetry }: MessageListProps) {
  return (
    <div role="log" aria-live="polite" className="flex flex-col gap-3">
      {messages.map((message, index) => (
        <MessageItem
          key={message.id}
          message={message}
          timeZone={timeZone}
          grouped={continuesGroup(message, messages[index - 1])}
          live={liveIds?.has(message.id)}
          onRetry={onRetry}
        />
      ))}
    </div>
  );
}

function isMultiselect(message: Message) {
  return !!(message.payload && "multiselect" in message.payload && (message.payload as InterruptPayload).multiselect);
}

export function MessageItem({
  message,
  timeZone,
  grouped,
  live,
  onRetry,
}: {
  message: Message;
  timeZone: string;
  grouped: boolean;
  live?: boolean;
  onRetry?: (message: Message) => void;
}) {
  switch (message.type) {
    case "briefing":
      return <BriefingCard message={message} timeZone={timeZone} />;
    case "interrupt":
      return <AssistantWithPills message={message} timeZone={timeZone} live={live} multiselect={isMultiselect(message)} freeText />;
    case "task_confirmation":
      // Buttons here; a clear typed yes or no is matched on the server.
      return <AssistantWithPills message={message} timeZone={timeZone} live={live} multiselect={isMultiselect(message)} />;
    case "scouring_suggestion":
      return (
        <AssistantWithPills
          message={message}
          timeZone={timeZone}
          live={live}
          // Rest is always last (design-system §7.1); earlier options are deep/light/passive focus.
          iconFor={(id) => {
            const options = message.options ?? [];
            const index = options.findIndex((option) => option.id === id);
            if (index === options.length - 1) return CoffeeIcon;
            return SCOURING_ICONS[index] ?? undefined;
          }}
        />
      );
    default:
      return <ChatBubble message={message} timeZone={timeZone} grouped={grouped} live={live} onRetry={() => onRetry?.(message)} />;
  }
}

/** An assistant text bubble with its option-pills row beneath, or — once answered — the recorded
 * answer as a user bubble (pills never re-render for a resolved message, PRD §5.1.2). Degrades to a
 * plain bubble when there are no options (e.g. a task_confirmation the backend didn't attach pills to). */
function AssistantWithPills({
  message,
  timeZone,
  live,
  multiselect,
  freeText,
  iconFor,
}: {
  message: Message;
  timeZone: string;
  live?: boolean;
  multiselect?: boolean;
  freeText?: boolean;
  iconFor?: (optionId: string) => LucideIcon | undefined;
}) {
  const resolved = message.resolved_at != null;
  const hasOptions = (message.options?.length ?? 0) > 0;
  return (
    <div className="flex flex-col items-start gap-2">
      <ChatBubble message={message} timeZone={timeZone} live={live} />
      {resolved ? (
        <ResolvedAnswer message={message} timeZone={timeZone} />
      ) : (
        hasOptions && <OptionPills message={message} multiselect={multiselect} freeText={freeText} iconFor={iconFor} />
      )}
    </div>
  );
}
