"use client";

import type { Message } from "@/lib/chat/queries";
import { formatTime } from "@/lib/chat/format";

/** The recorded answer to a resolved briefing/interrupt, shown as the user's outgoing bubble. */
export function ResolvedAnswer({ message, timeZone }: { message: Message; timeZone: string }) {
  const labelOf = (id: string) => message.options?.find((option) => option.id === id)?.label ?? id;
  const chosen = message.resolved_option_ids?.length
    ? message.resolved_option_ids.map(labelOf)
    : message.resolved_option_id
      ? [labelOf(message.resolved_option_id)]
      : [];
  const parts = [...chosen, ...(message.resolved_text ? [message.resolved_text] : [])];
  if (parts.length === 0) return null;
  const answer = parts.join(" · ");
  const at = message.resolved_at ?? message.created_at;

  return (
    <div className="flex w-full flex-col items-end gap-1">
      <div
        className="max-w-[85%] whitespace-pre-wrap break-words rounded-lg rounded-br-sm bg-accent-soft px-3.5 py-2.5 text-body text-ink"
        aria-label={`You, ${formatTime(at, timeZone)}: ${answer}`}
      >
        {answer}
      </div>
      <p className="text-xs tabular-nums text-ink-3">{formatTime(at, timeZone)}</p>
    </div>
  );
}
