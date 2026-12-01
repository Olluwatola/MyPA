"use client";

import { useState } from "react";

import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Textarea } from "@/components/ui/textarea";
import type { components } from "@/lib/api/schema";
import { useAnswerInterrupt } from "@/lib/interrupts/answer";

type MessageRead = components["schemas"]["MessageRead"];

/**
 * Renders a 1.11 `interrupt` message: the agent's question with its code-assigned options and a
 * free-text affordance. Single-answer is a radio group (pick one, or type your own); multi-select is
 * checkboxes plus an "add your own" box (the checks and the free text compose). Posts to the shared
 * feed-response endpoint; no option is pre-selected.
 *
 * shortcut: renders standalone against GET /feed + the resolve endpoint until the in-app feed list
 * and its SSE push land (F1.2 / F1.3), which will host this card in the chat stream.
 */
export function InterruptCard({ message }: { message: MessageRead }) {
  const options = message.options ?? [];
  const payload = message.payload;
  const multiselect = !!(payload && "multiselect" in payload && payload.multiselect);

  const answer = useAnswerInterrupt(message.id);
  const [selected, setSelected] = useState<string[]>([]);
  const [text, setText] = useState("");

  const answered = answer.isSuccess || message.resolved_at != null;
  const canSubmit = selected.length > 0 || text.trim().length > 0;

  if (answered) {
    return (
      <div className="rounded-md border border-border bg-surface p-4 text-sm text-ink-2" role="status">
        Answer sent.
      </div>
    );
  }

  function pick(id: string) {
    if (multiselect) {
      setSelected((current) => (current.includes(id) ? current.filter((x) => x !== id) : [...current, id]));
    } else {
      setSelected([id]); // single-answer: a radio choice and free text are mutually exclusive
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

  return (
    <div className="flex flex-col gap-3 rounded-md border border-border bg-surface p-4">
      <p className="text-sm font-medium text-ink">{message.content}</p>

      <div role={multiselect ? "group" : "radiogroup"} aria-label={message.content} className="flex flex-col gap-1.5">
        {options.map((option) => {
          const isSelected = selected.includes(option.id);
          return (
            <label
              key={option.id}
              className="flex cursor-pointer items-center gap-2.5 rounded-md px-2 py-2 text-sm text-ink hover:bg-muted"
            >
              {multiselect ? (
                <Checkbox checked={isSelected} onCheckedChange={() => pick(option.id)} />
              ) : (
                <input
                  type="radio"
                  name={`interrupt-${message.id}`}
                  checked={isSelected}
                  onChange={() => pick(option.id)}
                  className="size-4 accent-accent"
                />
              )}
              <span>{option.label}</span>
            </label>
          );
        })}
      </div>

      <Textarea
        value={text}
        onChange={(event) => changeText(event.target.value)}
        placeholder={multiselect ? "Add your own answer (optional)" : "Or type your own answer"}
        rows={2}
        aria-label="Your own answer"
      />

      <Button onClick={submit} disabled={!canSubmit || answer.isPending} className="self-end">
        {answer.isPending ? "Sending…" : "Send"}
      </Button>
    </div>
  );
}
