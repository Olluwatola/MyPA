import type { Message } from "./queries";

/** "9:02" — the time under a bubble (design-system §7.1), in the user's timezone, tabular. */
export function formatTime(iso: string, timeZone: string): string {
  return new Intl.DateTimeFormat("en-GB", {
    timeZone,
    hour: "numeric",
    minute: "2-digit",
    hour12: true,
  })
    .format(new Date(iso))
    .replace(/\s?[ap]m$/i, "");
}

/** "Thursday, 25 September" — the serif heading of a briefing card (design-system §7.1). */
export function formatBriefingDate(iso: string, timeZone: string): string {
  return new Intl.DateTimeFormat("en-GB", { timeZone, weekday: "long", day: "numeric", month: "long" }).format(
    new Date(iso),
  );
}

const GROUP_WINDOW_MS = 2 * 60_000;

/**
 * Whether `message` continues the turn above it (same side, within 2 min) so the metadata line can
 * be shown once per group (design-system §7.1).
 */
export function continuesGroup(message: Message, previous: Message | undefined): boolean {
  if (!previous || previous.role !== message.role) return false;
  if (previous.type !== "text" || message.type !== "text") return false;
  return new Date(message.created_at).getTime() - new Date(previous.created_at).getTime() < GROUP_WINDOW_MS;
}
