"use client";

import { Loader2Icon } from "lucide-react";
import dynamic from "next/dynamic";
import { useEffect, useRef, useState } from "react";

import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { errorMessage } from "@/lib/api/errors";
import { useMediaQuery } from "@/lib/use-media-query";
import {
  TELEGRAM_LINK_TTL_MS,
  TELEGRAM_POLL_MS,
  useIntegrationStatus,
  useTelegramLink,
} from "@/lib/settings/queries";
import { InlineError } from "./inline-error";

// shortcut: mirrors onboarding/telegram-step (the F1.4 QR flow) rather than extracting a shared
// component — extraction would ripple into F1.4's tests. Upgrade: lift a shared TelegramLinker when
// both features can be refactored together. The QR drawer itself is already shared (telegram-qr).
const TelegramQr = dynamic(() => import("@/components/onboarding/telegram-qr").then((m) => m.TelegramQr), {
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
 * The link panel shown under the Telegram row while it's unlinked. Computers get a QR code to scan;
 * phones get a button that opens Telegram. Linking finishes in the backend webhook when the user
 * presses Start, so this polls the status route until it sees the link.
 */
export function TelegramConnect({ onLinked }: { onLinked?: () => void }) {
  const desktop = useMediaQuery("(min-width: 768px)");
  const link = useTelegramLink({ enabled: true });
  const expired = useHasPassed(link.data ? link.dataUpdatedAt + TELEGRAM_LINK_TTL_MS : null);
  const [opened, setOpened] = useState(false);
  const linkUrl = link.data && !expired ? link.data.deep_link_url : null;
  const waiting = linkUrl !== null && (desktop || opened);

  const status = useIntegrationStatus({ pollMs: waiting ? TELEGRAM_POLL_MS : undefined });
  const connected = status.data?.telegram.connected ?? false;
  const wasConnected = useRef(connected);
  useEffect(() => {
    if (connected && !wasConnected.current) onLinked?.();
    wasConnected.current = connected;
  }, [connected, onLinked]);

  const getNewCode = () => {
    setOpened(false);
    link.refetch();
  };

  if (link.isError) {
    return (
      <div className="flex flex-col items-start gap-3">
        <InlineError>Couldn&apos;t get a Telegram link. {errorMessage(link.error)}</InlineError>
        <Button variant="outline" size="sm" onClick={getNewCode}>
          Try again
        </Button>
      </div>
    );
  }
  if (expired) {
    return (
      <div className="flex flex-col items-start gap-3">
        <p className="text-sm text-ink-2">This code expired.</p>
        <Button variant="outline" size="sm" onClick={getNewCode}>
          Get a new code
        </Button>
      </div>
    );
  }
  if (!linkUrl) {
    return <Skeleton aria-busy="true" aria-label="Loading" className="h-44 w-full rounded-lg" />;
  }

  return (
    <div className="flex flex-col gap-4">
      {desktop ? (
        <div className="flex items-center gap-6">
          <TelegramQr value={linkUrl} />
          <div className="flex flex-col gap-3">
            <p className="text-sm text-ink-2">Scan this with your phone&apos;s camera, then press Start in Telegram.</p>
            <a href={linkUrl} target="_blank" rel="noreferrer" className="text-sm font-medium text-accent underline">
              Or open Telegram on this computer
            </a>
          </div>
        </div>
      ) : (
        <Button asChild className="self-start">
          <a href={linkUrl} target="_blank" rel="noreferrer" onClick={() => setOpened(true)}>
            Open Telegram
          </a>
        </Button>
      )}
      {waiting && (
        <p className="flex items-center gap-2 text-sm text-ink-2">
          <Loader2Icon aria-hidden className="size-4 animate-spin" />
          Waiting for you to press Start in Telegram…
        </p>
      )}
    </div>
  );
}
