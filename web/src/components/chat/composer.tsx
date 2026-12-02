"use client";

import { ArrowUpIcon } from "lucide-react";
import { useState } from "react";

/**
 * The message composer (design-system §7.1): surface, level-1 card, auto-growing textarea (1–6
 * lines then scroll, 16px text), an `ArrowUp` send button disabled while empty. Enter sends;
 * Shift+Enter adds a line. The user bubble is optimistic, so the box clears on send; a failed send
 * surfaces "Not sent · Retry" on the bubble itself.
 *
 * shortcut: retry lives on the failed bubble (single source), not by re-filling the composer as
 * design-system §7.1 also describes. Upgrade: restore the text to the composer on error too.
 */
export function Composer({ onSend }: { onSend: (content: string) => void }) {
  const [text, setText] = useState("");

  const send = () => {
    const content = text.trim();
    if (!content) return;
    onSend(content);
    setText("");
  };

  return (
    <div className="flex items-end gap-2 rounded-lg border border-border bg-surface p-2 shadow-1">
      <textarea
        value={text}
        onChange={(event) => setText(event.target.value)}
        onKeyDown={(event) => {
          if (event.key === "Enter" && !event.shiftKey) {
            event.preventDefault();
            send();
          }
        }}
        rows={1}
        placeholder="Message MyPA…"
        aria-label="Message MyPA"
        className="field-sizing-content max-h-40 flex-1 resize-none bg-transparent px-2 py-1.5 text-body text-ink outline-none placeholder:text-ink-3"
      />
      <button
        type="button"
        onClick={send}
        disabled={text.trim().length === 0}
        aria-label="Send"
        className="flex size-9 shrink-0 items-center justify-center rounded-full bg-accent text-on-accent transition-[background-color,transform] duration-(--dur-press) ease-out hover:bg-accent-hover active:scale-97 disabled:opacity-50"
      >
        <ArrowUpIcon aria-hidden className="size-5" />
      </button>
    </div>
  );
}
