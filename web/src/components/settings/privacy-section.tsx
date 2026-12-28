"use client";

import { BrainIcon, Loader2Icon, Trash2Icon } from "lucide-react";
import { useState } from "react";

import { ConfirmDialog } from "@/components/confirm-dialog";
import { EmptyState } from "@/components/empty-state";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { useTimeZone } from "@/lib/auth/use-session";
import { formatAdded } from "@/lib/format/date";
import { useClearMemory, useDeleteMemoryItem, useMemoryList, type MemoryItem } from "@/lib/settings/queries";
import { InlineError } from "./inline-error";
import { SettingsSection } from "./section";

const SOURCE_LABEL: Record<MemoryItem["source_type"], string> = {
  conversation: "Conversation",
  email: "Email",
  calendar: "Calendar",
  notion: "Notion",
};

const CHANNEL_LABEL: Record<"in_app" | "telegram", string> = { in_app: "In-app", telegram: "Telegram" };

function itemMeta(item: MemoryItem, timeZone: string): string {
  const parts = [SOURCE_LABEL[item.source_type]];
  if (item.source_channel) parts.push(CHANNEL_LABEL[item.source_channel]);
  parts.push(formatAdded(item.created_at, timeZone));
  return parts.join(" · ");
}

function MemoryRow({ item, timeZone }: { item: MemoryItem; timeZone: string }) {
  const deleteItem = useDeleteMemoryItem();
  const [open, setOpen] = useState(false);
  return (
    <li className="flex items-start justify-between gap-4 border-b border-border py-3 last:border-b-0">
      <div className="flex min-w-0 flex-col gap-0.5">
        <span className="text-sm text-ink">{item.summary}</span>
        <span className="text-sm text-ink-2">{itemMeta(item, timeZone)}</span>
      </div>
      <Button
        variant="ghost"
        size="icon"
        className="size-8 shrink-0 text-ink-2"
        aria-label="Delete memory item"
        disabled={deleteItem.isPending}
        onClick={() => setOpen(true)}
      >
        {deleteItem.isPending ? (
          <Loader2Icon aria-hidden className="animate-spin" />
        ) : (
          <Trash2Icon aria-hidden className="size-4" />
        )}
      </Button>
      <ConfirmDialog
        open={open}
        onOpenChange={setOpen}
        title="Delete this memory item?"
        description="MyPA will forget this. It can't be undone."
        confirmLabel="Delete"
        onConfirm={() => item.id && deleteItem.mutate(item.id)}
      />
    </li>
  );
}

function MemorySkeleton() {
  return (
    <ul aria-busy="true" aria-label="Loading memory" className="flex flex-col">
      {Array.from({ length: 4 }, (_, i) => (
        <li key={i} className="flex items-center justify-between gap-4 border-b border-border py-3">
          <div className="flex flex-1 flex-col gap-1.5">
            <Skeleton className="h-4 w-3/4" />
            <Skeleton className="h-3 w-32" />
          </div>
          <Skeleton className="size-8 rounded-md" />
        </li>
      ))}
    </ul>
  );
}

function ClearAllButton() {
  const clear = useClearMemory();
  const [open, setOpen] = useState(false);
  return (
    <>
      <Button
        variant="outline"
        size="sm"
        className="self-start text-danger"
        disabled={clear.isPending}
        onClick={() => setOpen(true)}
      >
        {clear.isPending && <Loader2Icon aria-hidden className="animate-spin" />}
        Clear all
      </Button>
      <ConfirmDialog
        open={open}
        onOpenChange={setOpen}
        title="Clear all memory?"
        description="This erases your conversations and everything MyPA has learned about you. Tasks, goals, briefing rules and your account stay. It can't be undone."
        confirmLabel="Clear all memory"
        onConfirm={() => clear.mutate()}
      />
    </>
  );
}

export function PrivacySection() {
  const list = useMemoryList();
  const timeZone = useTimeZone();

  let body;
  if (list.isPending) {
    body = <MemorySkeleton />;
  } else if (list.isError) {
    body = (
      <div className="flex flex-col items-start gap-3">
        <InlineError>Couldn&apos;t load your stored memory. Check your connection and try again.</InlineError>
        <Button variant="outline" size="sm" onClick={() => list.refetch()}>
          Try again
        </Button>
      </div>
    );
  } else {
    const items = list.data.pages.flatMap((page) => page.data);
    if (items.length === 0) {
      // "Clear all" stays: there can be conversations to erase with nothing learned from them.
      body = (
        <div className="flex flex-col gap-4">
          <ClearAllButton />
          <EmptyState icon={BrainIcon} title="Nothing stored yet.">
            As you use MyPA, what it learns about you shows up here.
          </EmptyState>
        </div>
      );
    } else {
      body = (
        <div className="flex flex-col gap-4">
          <ClearAllButton />
          <ul aria-label="Stored memory" className="flex flex-col">
            {items.map((item) => (
              <MemoryRow key={item.id} item={item} timeZone={timeZone} />
            ))}
          </ul>
          {list.hasNextPage && (
            <Button
              variant="outline"
              className="mx-auto"
              disabled={list.isFetchingNextPage}
              onClick={() => list.fetchNextPage()}
            >
              {list.isFetchingNextPage && <Loader2Icon aria-hidden className="animate-spin" />}
              Load more
            </Button>
          )}
        </div>
      );
    }
  }

  return (
    <SettingsSection id="privacy" title="Memory" description="What MyPA has learned and stored about you.">
      {body}
    </SettingsSection>
  );
}
