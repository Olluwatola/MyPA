import { RefreshCwIcon } from "lucide-react";

/**
 * The "Reconnecting…" banner (design-system §6.2 / §7.6). The stream only sets `visible` after 3 s
 * of a dropped connection, and clears it silently on reconnect — this just renders the slot.
 */
export function ReconnectingBanner({ visible }: { visible: boolean }) {
  if (!visible) return null;
  return (
    <div
      role="status"
      className="flex justify-center px-4 pt-2 duration-(--dur-small) ease-out motion-safe:animate-in motion-safe:slide-in-from-top-2 motion-reduce:animate-in motion-reduce:fade-in"
    >
      <p className="flex items-center gap-2 rounded-lg bg-warning-soft px-4 py-2 text-sm font-medium text-warning shadow-2">
        <RefreshCwIcon aria-hidden className="size-4" />
        Reconnecting…
      </p>
    </div>
  );
}
