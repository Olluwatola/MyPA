"use client";

import type { LucideIcon } from "lucide-react";
import { useState } from "react";

import { Button } from "@/components/ui/button";
import { Textarea } from "@/components/ui/textarea";
import { useAnswerFeedMessage } from "@/lib/interrupts/answer";
import type { Message } from "@/lib/chat/queries";
import { cn } from "@/lib/utils";

type OptionPillsProps = {
  message: Message;
  /** Per-option leading icon (the Scouring effort icons). */
  iconFor?: (optionId: string) => LucideIcon | undefined;
  /** interrupt (1.11): the question takes several answers and always offers a free-text box. */
  multiselect?: boolean;
  freeText?: boolean;
};

const PILL =
  "inline-flex items-center gap-1.5 rounded-full border border-border-strong bg-surface px-3.5 text-sm font-medium text-ink h-9 pointer-coarse:h-11 transition-[background-color,transform] duration-(--dur-press) ease-out active:scale-97 hover:bg-muted";

/**
 * The option-pills row under an assistant message (design-system §7.1). Simple mode (briefing
 * directions, task confirmations, Scouring): one tap posts the answer — the renderer then retires
 * the row and shows the choice as a user bubble (resolved state, backend source of truth). `freeText`
 * mode (hosting the 1.11 interrupt-card inline) adds selectable pills + a free-text box + Send.
 */
export function OptionPills({ message, iconFor, multiselect = false, freeText = false }: OptionPillsProps) {
  const options = message.options ?? [];
  const answer = useAnswerFeedMessage(message.id, message.conversation_id);
  const [selected, setSelected] = useState<string[]>([]);
  const [text, setText] = useState("");

  function pick(id: string) {
    if (multiselect) {
      setSelected((current) => (current.includes(id) ? current.filter((x) => x !== id) : [...current, id]));
    } else {
      setSelected([id]); // single-answer: a pill choice and free text are mutually exclusive
      setText("");
    }
  }

  function changeText(value: string) {
    setText(value);
    if (!multiselect && value) setSelected([]);
  }

  function submit() {
    if (multiselect) {
      answer.mutate({ option_ids: selected, text: text.trim() || undefined });
    } else if (selected.length > 0) {
      answer.mutate({ option_id: selected[0] });
    } else {
      answer.mutate({ text: text.trim() });
    }
  }

  // Simple mode: one tap is the whole answer.
  if (!freeText && !multiselect) {
    return (
      <div role="group" aria-label={message.content} className="flex flex-wrap gap-2">
        {options.map((option) => {
          const Icon = iconFor?.(option.id);
          return (
            <button
              key={option.id}
              type="button"
              aria-label={`Reply: ${option.label}`}
              disabled={answer.isPending}
              onClick={() => answer.mutate({ option_id: option.id })}
              className={PILL}
            >
              {Icon && <Icon aria-hidden className="size-4 text-ink-2" />}
              {option.label}
            </button>
          );
        })}
      </div>
    );
  }

  const canSubmit = selected.length > 0 || text.trim().length > 0;
  return (
    <div className="flex flex-col gap-2">
      <div role="group" aria-label={message.content} className="flex flex-wrap gap-2">
        {options.map((option) => {
          const isSelected = selected.includes(option.id);
          return (
            <button
              key={option.id}
              type="button"
              aria-pressed={isSelected}
              aria-label={`Reply: ${option.label}`}
              onClick={() => pick(option.id)}
              className={cn(PILL, isSelected && "border-accent bg-accent-soft text-accent-ink")}
            >
              {option.label}
            </button>
          );
        })}
      </div>
      {freeText && (
        <Textarea
          value={text}
          onChange={(event) => changeText(event.target.value)}
          placeholder={multiselect ? "Add your own answer (optional)" : "Or type your own answer"}
          rows={2}
          aria-label="Your own answer"
        />
      )}
      <Button onClick={submit} disabled={!canSubmit || answer.isPending} size="sm" className="self-start">
        {answer.isPending ? "Sending…" : "Send"}
      </Button>
    </div>
  );
}
