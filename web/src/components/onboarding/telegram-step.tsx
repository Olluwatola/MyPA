"use client";

import { Loader2Icon } from "lucide-react";
import dynamic from "next/dynamic";
import { useEffect, useRef, useState } from "react";

import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { errorMessage } from "@/lib/api/errors";
import {
  TELEGRAM_LINK_TTL_MS,
  TELEGRAM_POLL_MS,
  useIntegrationStatus,
  useTelegramLink,
} from "@/lib/onboarding/queries";
import { useMediaQuery } from "@/lib/use-media-query";
import { ConnectedLine, InlineError, StepFooter, StepIntro, type StepProps } from "./step-parts";

const TelegramQr = dynamic(() => import("./telegram-qr").then((m) => m.TelegramQr), {
  ssr: false,
  loading: () => <Skeleton className="size-44 shrink-0 rounded-md" />,
});

/** True once `expiresAt` has passed; re-renders at that moment. */
function useHasPassed(expiresAt: number | null): boolean {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    if (expiresAt === null) return;
    const timer = setTimeout(() => setNow(Date.now()), Math.max(0, expiresAt - Date.now()));
    return () => clearTimeout(timer);
  }, [expiresAt]);
  return expiresAt !== null && now >= expiresAt;
}

/**
 * Step 2 — optional (plan §1.3). Phones get a button that opens Telegram; computers get a QR code
 * to scan with the phone, plus a link for Telegram Desktop. Linking finishes in the backend's
 * webhook when the user presses Start, so the step polls the status route until it sees it.
 */
export function TelegramStep({ integrations, goTo, announce }: StepProps) {
  const desktop = useMediaQuery("(min-width: 768px)");
  const connected = integrations.telegram.connected;
  const link = useTelegramLink({ enabled: !connected });
  const expired = useHasPassed(link.data ? link.dataUpdatedAt + TELEGRAM_LINK_TTL_MS : null);
  const [opened, setOpened] = useState(false);
  const linkUrl = link.data && !expired ? link.data.deep_link_url : null;
  const waiting = !connected && linkUrl !== null && (desktop || opened);

  useIntegrationStatus({ pollMs: waiting ? TELEGRAM_POLL_MS : undefined });

  const wasConnected = useRef(connected);
  useEffect(() => {
    if (connected && !wasConnected.current) announce("Telegram connected");
    wasConnected.current = connected;
  }, [connected, announce]);

  const getNewCode = () => {
    setOpened(false);
    link.refetch();
  };

  return (
    <section className="flex flex-col gap-6">
      <StepIntro title="Chat with MyPA on Telegram.">
        <p>Optional. Get your briefings and answer MyPA&apos;s questions in Telegram as well as here.</p>
      </StepIntro>

      {connected ? (
        <ConnectedLine>Telegram connected</ConnectedLine>
      ) : link.isError ? (
        <div className="flex flex-col items-start gap-3">
          <InlineError>Couldn&apos;t get a Telegram link. {errorMessage(link.error)}</InlineError>
          <Button variant="outline" onClick={getNewCode}>
            Try again
          </Button>
        </div>
      ) : expired ? (
        <div className="flex flex-col items-start gap-3">
          <p>This code expired.</p>
          <Button variant="outline" onClick={getNewCode}>
            Get a new code
          </Button>
        </div>
      ) : !linkUrl ? (
        <Skeleton aria-busy="true" aria-label="Loading" className="h-44 w-full rounded-lg" />
      ) : (
        <div className="flex flex-col gap-4">
          {desktop && (
            <div className="flex items-center gap-6">
              <TelegramQr value={linkUrl} />
              <div className="flex flex-col gap-3">
                <p className="text-ink-2">Scan this with your phone&apos;s camera, then press Start in Telegram.</p>
                <a
                  href={linkUrl}
                  target="_blank"
                  rel="noreferrer"
                  className="text-sm font-medium text-accent underline"
                >
                  Or open Telegram on this computer
                </a>
              </div>
            </div>
          )}
          {waiting && (
            <p className="flex items-center gap-2 text-sm text-ink-2">
              <Loader2Icon aria-hidden className="size-4 animate-spin" />
              Waiting for you to press Start in Telegram…
            </p>
          )}
        </div>
      )}

      <StepFooter onBack={() => goTo("google")}>
        {connected ? (
          <Button onClick={() => goTo("notion")}>Continue</Button>
        ) : (
          <>
            <Button variant="ghost" onClick={() => goTo("notion")}>
              Skip for now
            </Button>
            {!desktop && linkUrl && (
              <Button asChild>
                <a href={linkUrl} target="_blank" rel="noreferrer" onClick={() => setOpened(true)}>
                  Connect Telegram
                </a>
              </Button>
            )}
          </>
        )}
      </StepFooter>
    </section>
  );
}
