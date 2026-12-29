"use client";

import { ClockIcon } from "lucide-react";

import type { Message } from "@/lib/chat/queries";
import { formatTime } from "@/lib/chat/format";
import { cn } from "@/lib/utils";
import { Markdown } from "./markdown";

type ChatBubbleProps = {
  message: Message;
  /** The user's timezone, for the metadata time. */
  timeZone: string;
  /** Hide the "MyPA · 9:02" line — this turn groups with the one above it. */
  grouped?: boolean;
  /** Live SSE arrival: fade + rise (history does not animate, §6.2). */
  live?: boolean;
  onRetry?: () => void;
};

/**
 * One text turn. Assistant left (muted fill), user right (accent-soft), radius 14px with a 4px
 * speaker-corner, no border/shadow, max 85% of the column. The time line sits below in `--ink-3`.
 */
export function ChatBubble({ message, timeZone, grouped, live, onRetry }: ChatBubbleProps) {
  const isUser = message.role === "user";
  // An approval shows exactly what will be saved or sent (an email draft), so never as Markdown.
  const plain = isUser || message.type === "task_confirmation";
  const failed = message.pending === "failed";
  const waiting = message.pending === "sending";
  const label = isUser ? formatTime(message.created_at, timeZone) : `MyPA · ${formatTime(message.created_at, timeZone)}`;

  return (
    <div
      className={cn(
        "flex flex-col gap-1",
        isUser ? "items-end" : "items-start",
        live && "motion-safe:animate-in motion-safe:fade-in motion-safe:slide-in-from-bottom-1 duration-(--dur-overlay) ease-out",
      )}
    >
      <div
        className={cn(
          "max-w-[85%] break-words px-3.5 py-2.5 text-body text-ink",
          // Assistant turns are Markdown (its own block spacing); plain text keeps its literal newlines.
          isUser ? "rounded-lg rounded-br-sm bg-accent-soft" : "rounded-lg rounded-bl-sm bg-muted",
          plain && "whitespace-pre-wrap",
          waiting && "opacity-70",
        )}
        aria-label={`${isUser ? "You" : "MyPA"}, ${formatTime(message.created_at, timeZone)}: ${message.content}`}
      >
        {plain ? message.content : <Markdown>{message.content}</Markdown>}
      </div>
      {failed ? (
        <p className="text-xs text-danger">
          Not sent ·{" "}
          <button type="button" onClick={onRetry} className="underline underline-offset-2">
            Retry
          </button>
        </p>
      ) : waiting ? (
        <p className="flex items-center gap-1 text-xs text-ink-3">
          <ClockIcon aria-hidden className="size-3" />
          Waiting to send
        </p>
      ) : (
        !grouped && <p className="text-xs tabular-nums text-ink-3">{label}</p>
      )}
    </div>
  );
}
