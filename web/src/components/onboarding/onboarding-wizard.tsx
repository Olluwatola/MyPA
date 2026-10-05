"use client";

import { Loader2Icon } from "lucide-react";
import { useSearchParams } from "next/navigation";
import { useCallback, useEffect, useRef, useState } from "react";

import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { useAuth } from "@/lib/auth/use-session";
import { useIntegrationStatus, useOnboardingStatus } from "@/lib/onboarding/queries";
import { resolveStep, type Step } from "@/lib/onboarding/steps";
import { useSearchNavigate } from "@/lib/use-search-state";
import { FinishMoment } from "./finish-moment";
import { GoalsStep, READING_INBOX_TEXT } from "./goals-step";
import { GoogleStep } from "./google-step";
import { NotionStep } from "./notion-step";
import { StepIndicator } from "./step-indicator";
import { InlineError, type Arrival, type StepProps } from "./step-parts";
import { TelegramStep } from "./telegram-step";

const PROVIDER_NAME: Record<string, string> = { google: "Google", notion: "Notion" };

export function OnboardingSkeleton() {
  return (
    <div aria-busy="true" aria-label="Loading" className="flex flex-col gap-6">
      <Skeleton className="h-8 w-full" />
      <Skeleton className="h-9 w-4/5" />
      <Skeleton className="h-20 w-full" />
      <Skeleton className="ml-auto h-10 w-40" />
    </div>
  );
}

/**
 * Full-screen setup (PRD §5.2, plan §7). The step lives in the URL (`?step=`), so a refresh keeps
 * it and the browser's Back works. The backend's OAuth callbacks come back here with `connected`
 * or `integration_error` in the URL: read once, shown inline, then cleaned out of the address.
 */
export function OnboardingWizard() {
  const { logout } = useAuth();
  const searchParams = useSearchParams();
  const navigate = useSearchNavigate();
  const integrations = useIntegrationStatus();
  const onboarding = useOnboardingStatus();
  const [finished, setFinished] = useState(false);

  const [arrival] = useState<Arrival>(() => ({
    connected: searchParams.get("connected"),
    error: searchParams.get("integration_error"),
    provider: searchParams.get("provider"),
  }));
  const [announcement, setAnnouncement] = useState(() =>
    arrival.connected && PROVIDER_NAME[arrival.connected] ? `${PROVIDER_NAME[arrival.connected]} connected` : "",
  );
  const announce = useCallback((message: string) => setAnnouncement(message), []);

  const step = integrations.data ? resolveStep(searchParams.get("step"), integrations.data) : null;

  // Pin the step in the URL. Without it the step is worked out from what's connected, so linking
  // Telegram would jump straight to Notion and skip the "Telegram connected" confirmation.
  const urlStep = searchParams.get("step");
  const hasArrivalParams = searchParams.has("connected") || searchParams.has("integration_error");
  useEffect(() => {
    if (step && (step !== urlStep || hasArrivalParams)) {
      navigate({ step, connected: null, integration_error: null, provider: null }, "replace");
    }
  }, [step, urlStep, hasArrivalParams, navigate]);

  // Each step's <h1> takes focus when the step changes (not on first load), so screen readers
  // and keyboard users start at the top of the new step.
  const content = useRef<HTMLDivElement>(null);
  const shownStep = useRef(false);
  useEffect(() => {
    if (!step) return;
    if (shownStep.current) content.current?.querySelector("h1")?.focus();
    shownStep.current = true;
  }, [step]);

  if (finished) return <FinishMoment />;

  const goTo = (next: Step) => navigate({ step: next }, "push");
  const readingInbox =
    onboarding.data?.onboarding_status === "pending" && (step === "telegram" || step === "notion");

  let body;
  if (integrations.data && step) {
    const props: StepProps = { integrations: integrations.data, arrival, goTo, announce };
    body = {
      google: <GoogleStep {...props} />,
      telegram: <TelegramStep {...props} />,
      notion: <NotionStep {...props} />,
      goals: <GoalsStep {...props} onFinished={() => setFinished(true)} />,
    }[step];
  } else if (integrations.isError) {
    body = (
      <div className="flex flex-col items-start gap-3">
        <InlineError>Couldn&apos;t load your setup. Check your connection and try again.</InlineError>
        <Button variant="outline" onClick={() => integrations.refetch()}>
          Try again
        </Button>
      </div>
    );
  } else {
    body = <OnboardingSkeleton />;
  }

  return (
    <main className="mx-auto flex min-h-dvh w-full max-w-lg flex-col gap-8 px-4 py-6 sm:py-10">
      <header className="flex items-center justify-between">
        <span className="font-serif text-title font-medium">MyPA</span>
        <Button variant="ghost" size="sm" className="-mr-3 text-ink-2" onClick={() => logout()}>
          Log out
        </Button>
      </header>

      {step && <StepIndicator step={step} />}

      {readingInbox && (
        <p className="-mt-4 flex items-center gap-2 text-sm text-ink-2">
          <Loader2Icon aria-hidden className="size-4 animate-spin" />
          {READING_INBOX_TEXT}
        </p>
      )}

      <div ref={content}>{body}</div>

      <p aria-live="polite" className="sr-only">
        {announcement}
      </p>
    </main>
  );
}
