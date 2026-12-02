import { CalendarDaysIcon, CheckSquareIcon, TargetIcon, type LucideIcon } from "lucide-react";
import Link from "next/link";

import type { components } from "@/lib/api/schema";

type SourceRef = components["schemas"]["SourceRef"];

const REF: Record<SourceRef["kind"], { icon: LucideIcon; label: string; href: (id: string) => string | null }> = {
  task: { icon: CheckSquareIcon, label: "Task", href: (id) => `/tasks?task=${id}` },
  goal: { icon: TargetIcon, label: "Goal", href: (id) => `/goals?goal=${id}` },
  // Calendar events have no detail page in Phase 1 — shown as a non-link chip.
  event: { icon: CalendarDaysIcon, label: "Event", href: () => null },
};

/** Renders a briefing item's / option's `source_refs` as deep links into Tasks and Goals (1.10.11). */
export function SourceRefLinks({ refs }: { refs: SourceRef[] | undefined }) {
  if (!refs || refs.length === 0) return null;
  return (
    <div className="mt-1.5 flex flex-wrap gap-1.5">
      {refs.map((ref) => {
        const { icon: Icon, label, href } = REF[ref.kind];
        const to = href(ref.id);
        const content = (
          <>
            <Icon aria-hidden className="size-3" />
            {label}
          </>
        );
        const className =
          "inline-flex items-center gap-1 rounded-full bg-sunken px-2 py-0.5 text-xs font-medium text-ink-2";
        return to ? (
          <Link key={`${ref.kind}-${ref.id}`} href={to} className={className}>
            {content}
          </Link>
        ) : (
          <span key={`${ref.kind}-${ref.id}`} className={className}>
            {content}
          </span>
        );
      })}
    </div>
  );
}
