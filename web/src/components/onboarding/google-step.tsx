"use client";

import { Loader2Icon } from "lucide-react";

import { Button } from "@/components/ui/button";
import { useConnect } from "@/lib/onboarding/queries";
import { isGoogleConnected } from "@/lib/onboarding/steps";
import { GoogleMark } from "./google-mark";
import {
  ConnectedLine,
  connectErrorMessage,
  InlineError,
  StepFooter,
  StepIntro,
  type StepProps,
} from "./step-parts";

/** Step 1 — required (PRD §5.2): there's no Skip and no Back. */
export function GoogleStep({ integrations, arrival, goTo }: StepProps) {
  const { connect, pending, error } = useConnect("google");
  const connected = isGoogleConnected(integrations);
  const arrivalError = arrival.provider === "google" ? arrival.error : null;

  return (
    <section className="flex flex-col gap-6">
      <StepIntro title="Connect your email and calendar.">
        <p>
          MyPA reads your starred and important email from the last 14 days and your calendar for the next 14
          days, to learn what you&apos;re working on.
        </p>
        <p>It never sends, deletes or changes anything without asking you first.</p>
      </StepIntro>

      {connected ? (
        <ConnectedLine>Connected as {integrations.email.account}</ConnectedLine>
      ) : (
        <>
          {arrivalError && (
            <InlineError>
              {connectErrorMessage(arrivalError, "Google")} MyPA needs your email and calendar to get started.
            </InlineError>
          )}
          {error && <InlineError>{error}</InlineError>}
        </>
      )}

      <StepFooter>
        {connected ? (
          <Button onClick={() => goTo("telegram")}>Continue</Button>
        ) : (
          <Button onClick={connect} disabled={pending}>
            {pending ? <Loader2Icon aria-hidden className="animate-spin" /> : <GoogleMark />}
            Connect Google
          </Button>
        )}
      </StepFooter>
    </section>
  );
}
