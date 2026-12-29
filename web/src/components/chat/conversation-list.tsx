"use client";

import { PencilIcon, PlusIcon, Trash2Icon } from "lucide-react";
import { useState } from "react";

import { ConfirmDialog } from "@/components/confirm-dialog";
import { Button } from "@/components/ui/button";
import { useTimeZone } from "@/lib/auth/use-session";
import type { components } from "@/lib/api/schema";
import { useDeleteConversation, useRenameConversation } from "@/lib/chat/queries";
import { dayOf, formatDay, todayIn } from "@/lib/format/date";
import { formatTime } from "@/lib/chat/format";
import { cn } from "@/lib/utils";

type Conversation = components["schemas"]["ConversationRead"];

function activityLabel(at: string, timeZone: string): string {
  const day = dayOf(at, timeZone);
  return day === todayIn(timeZone) ? formatTime(at, timeZone) : formatDay(day, timeZone);
}

type ConversationListProps = {
  conversations: Conversation[];
  selectedId: string | null;
  onSelect: (id: string) => void;
  onNew: () => void;
  onDeleted: (id: string) => void;
  creating?: boolean;
};

export function ConversationList({ conversations, selectedId, onSelect, onNew, onDeleted, creating }: ConversationListProps) {
  const timeZone = useTimeZone();
  // Held here, not in the row: the row goes away with the conversation.
  const remove = useDeleteConversation();
  const [deleting, setDeleting] = useState<string | null>(null);

  return (
    <div className="flex h-full flex-col">
      <div className="p-2">
        <Button variant="outline" className="w-full justify-start" onClick={onNew} disabled={creating}>
          <PlusIcon aria-hidden />
          New conversation
        </Button>
      </div>
      <ul className="flex-1 overflow-y-auto px-2 pb-2">
        {conversations.map((conversation) => (
          <li key={conversation.id}>
            <ConversationRow
              conversation={conversation}
              active={conversation.id === selectedId}
              timeZone={timeZone}
              onSelect={() => onSelect(conversation.id!)}
              onDelete={() => setDeleting(conversation.id!)}
            />
          </li>
        ))}
      </ul>
      <ConfirmDialog
        open={deleting !== null}
        onOpenChange={(open) => !open && setDeleting(null)}
        title="Delete this conversation?"
        description="Its messages are erased. Tasks, goals and learned facts stay. Telegram keeps its own copy. This can't be undone."
        confirmLabel="Delete conversation"
        onConfirm={() => {
          const id = deleting!;
          remove.mutate(id, { onSuccess: () => onDeleted(id) });
        }}
      />
    </div>
  );
}

function ConversationRow({
  conversation,
  active,
  timeZone,
  onSelect,
  onDelete,
}: {
  conversation: Conversation;
  active: boolean;
  timeZone: string;
  onSelect: () => void;
  onDelete: () => void;
}) {
  const [editing, setEditing] = useState(false);
  const [title, setTitle] = useState(conversation.title);
  const rename = useRenameConversation();

  const save = () => {
    const trimmed = title.trim();
    setEditing(false);
    if (trimmed && trimmed !== conversation.title) {
      rename.mutate({ id: conversation.id!, title: trimmed });
    } else {
      setTitle(conversation.title);
    }
  };

  if (editing) {
    return (
      <input
        autoFocus
        value={title}
        onChange={(event) => setTitle(event.target.value)}
        onBlur={save}
        onKeyDown={(event) => {
          if (event.key === "Enter") save();
          if (event.key === "Escape") {
            setTitle(conversation.title);
            setEditing(false);
          }
        }}
        aria-label="Conversation title"
        className="w-full rounded-md border border-border-strong bg-surface px-3 py-2 text-sm text-ink outline-none"
      />
    );
  }

  return (
    <div
      className={cn(
        "group flex items-center gap-2 rounded-md px-3 py-2 hover:bg-muted",
        active && "bg-sunken hover:bg-sunken",
      )}
    >
      <button type="button" onClick={onSelect} className="flex min-w-0 flex-1 flex-col items-start text-left">
        <span className="w-full truncate text-sm font-medium text-ink">{conversation.title}</span>
        <span className="text-xs tabular-nums text-ink-3">{activityLabel(conversation.last_activity_at, timeZone)}</span>
      </button>
      {active && (
        <button
          type="button"
          onClick={() => {
            setTitle(conversation.title);
            setEditing(true);
          }}
          aria-label="Rename conversation"
          className="shrink-0 rounded-md p-1 text-ink-3 hover:bg-muted hover:text-ink-2"
        >
          <PencilIcon aria-hidden className="size-4" />
        </button>
      )}
      <button
        type="button"
        onClick={onDelete}
        aria-label={`Delete conversation: ${conversation.title}`}
        className="shrink-0 rounded-md p-1 text-ink-3 hover:bg-muted hover:text-danger"
      >
        <Trash2Icon aria-hidden className="size-4" />
      </button>
    </div>
  );
}
