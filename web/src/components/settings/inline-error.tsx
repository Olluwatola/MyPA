import { CircleAlertIcon } from "lucide-react";
import type { ReactNode } from "react";

/** An inline, local error message (design-system §7.6) — used where a toast doesn't fit. */
export function InlineError({ children }: { children: ReactNode }) {
  return (
    <p role="alert" className="flex items-start gap-1.5 text-sm text-danger">
      <CircleAlertIcon aria-hidden className="mt-0.5 size-4 shrink-0" />
      <span>{children}</span>
    </p>
  );
}
