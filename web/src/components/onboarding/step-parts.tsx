import { ArrowLeftIcon, CircleAlertIcon, CircleCheckIcon } from "lucide-react";
import type { ReactNode } from "react";

import { Button } from "@/components/ui/button";
import type { IntegrationStatus, Step } from "@/lib/onboarding/steps";

/** What the backend's OAuth callback put in the URL when it sent the browser back (read once). */
export type Arrival = {
  connected: string | null;
  error: string | null;
  provider: string | null;
};

export type StepProps = {
  integrations: IntegrationStatus;
  arrival: Arrival;
  goTo: (step: Step) => void;
  /** Read out by the wizard's polite live region. */
  announce: (message: string) => void;
};

/** Message for a failed connect, by the callback's `integration_error` value. */
export function connectErrorMessage(error: string, provider: "Google" | "Notion"): string {
  if (error === "denied") return `${provider} wasn't connected.`;
  if (error === "state") return "Connecting took too long or was interrupted. Try again.";
  return `${provider} didn't finish connecting. Try again.`;
}

/** Serif step title (design-system §7.5). Focusable so the wizard can move focus to it on step change. */
export function StepHeading({ children }: { children: ReactNode }) {
  return (
    <h1 tabIndex={-1} className="font-serif text-display font-medium">
      {children}
    </h1>
  );
}

export function StepIntro({ title, children }: { title: string; children: ReactNode }) {
  return (
    <div className="flex flex-col gap-3">
      <StepHeading>{title}</StepHeading>
      <div className="flex flex-col gap-2 text-ink-2">{children}</div>
    </div>
  );
}

/**
 * Back on the left, the step's actions on the right (primary last). On phones everything stacks,
 * primary on top. DOM order stays Back → secondary → primary, so Tab follows what's on screen.
 */
export function StepFooter({ onBack, children }: { onBack?: () => void; children?: ReactNode }) {
  return (
    <div className="flex flex-col-reverse gap-3 border-t pt-6 sm:flex-row sm:items-center">
      {onBack && (
        <Button variant="ghost" onClick={onBack} className="sm:-ml-3">
          <ArrowLeftIcon aria-hidden />
          Back
        </Button>
      )}
      <div className="flex flex-col-reverse gap-3 sm:ml-auto sm:flex-row sm:items-center">{children}</div>
    </div>
  );
}

export function InlineError({ children }: { children: ReactNode }) {
  return (
    <p role="alert" className="flex items-start gap-1.5 text-sm text-danger">
      <CircleAlertIcon aria-hidden className="mt-0.5 size-4 shrink-0" />
      <span>{children}</span>
    </p>
  );
}

export function ConnectedLine({ children }: { children: ReactNode }) {
  return (
    <p className="flex items-center gap-2 font-medium">
      <CircleCheckIcon aria-hidden className="size-5 shrink-0 text-success" />
      <span>{children}</span>
    </p>
  );
}
