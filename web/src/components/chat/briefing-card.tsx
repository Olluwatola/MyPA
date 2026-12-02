"use client";

import type { components } from "@/lib/api/schema";
import { formatBriefingDate } from "@/lib/chat/format";
import type { Message } from "@/lib/chat/queries";
import { OptionPills } from "./option-pills";
import { ResolvedAnswer } from "./resolved-answer";
import { SourceRefLinks } from "./source-ref-links";

type BriefingPayload = components["schemas"]["BriefingPayload"];

/**
 * A briefing isn't a bubble — it's a level-1 card in the assistant's column (design-system §7.1):
 * serif date heading, the "what changed" items with their source-ref deep links, then the direction
 * pills. Once answered it reloads as plain history (the recorded direction shows as a user bubble).
 */
export function BriefingCard({ message, timeZone }: { message: Message; timeZone: string }) {
  const payload = message.payload && "what_changed" in message.payload ? (message.payload as BriefingPayload) : null;
  const resolved = message.resolved_at != null;

  return (
    <div className="flex flex-col items-start gap-2">
      <div className="w-full max-w-[85%] rounded-lg bg-surface p-5 shadow-1">
        <h2 className="font-serif text-title font-medium text-ink">{formatBriefingDate(message.created_at, timeZone)}</h2>
        {message.content && <p className="mt-2 text-body text-ink-2">{message.content}</p>}
        {payload && payload.what_changed.length > 0 && (
          <ul className="mt-3 flex flex-col gap-2">
            {payload.what_changed.map((item, index) => (
              <li key={index} className="text-body text-ink">
                {item.text}
                <SourceRefLinks refs={item.source_refs} />
              </li>
            ))}
          </ul>
        )}
        {!resolved && (message.options?.length ?? 0) > 0 && (
          <div className="mt-4 border-t border-border pt-4">
            <OptionPills message={message} />
          </div>
        )}
      </div>
      {resolved && <ResolvedAnswer message={message} timeZone={timeZone} />}
    </div>
  );
}
