"use client";

import { Loader2Icon } from "lucide-react";

import { Button } from "@/components/ui/button";
import { useConnect, useDisconnectNotion } from "@/lib/onboarding/queries";
import {
  ConnectedLine,
  connectErrorMessage,
  InlineError,
  StepFooter,
  StepIntro,
  type StepProps,
} from "./step-parts";

function pagesText(count: number): string {
  if (count === 0) return "MyPA can't read any pages yet. Share pages with MyPA in Notion to bring them in.";
  const pages = count === 1 ? "1 page" : `${count} pages`;
  return `MyPA can now read ${pages} — the ones you picked and the pages inside them. To change this, share or unshare pages in Notion.`;
}

/** Step 3 — optional. Notion's own page picker runs inside its consent screen. */
export function NotionStep({ integrations, arrival, goTo }: StepProps) {
  const { connect, pending, error } = useConnect("notion");
  const disconnect = useDisconnectNotion();
  const notion = integrations.notion;
  const arrivalError = arrival.provider === "notion" ? arrival.error : null;

  return (
    <section className="flex flex-col gap-6">
      <StepIntro title="Bring in your Notion pages.">
        <p>
          Optional. Notion will ask which pages MyPA can read. Pages inside the ones you pick come along too, so
          MyPA can find tasks and goals in them.
        </p>
      </StepIntro>

      {notion.connected ? (
        <div className="flex flex-col items-start gap-3">
          <ConnectedLine>Notion connected{notion.workspace_name && ` · ${notion.workspace_name}`}</ConnectedLine>
          <p className="text-ink-2">{pagesText(notion.shared_page_count ?? 0)}</p>
          <Button
            variant="link"
            className="h-auto px-0 text-ink-2"
            disabled={disconnect.isPending}
            onClick={() => disconnect.mutate()}
          >
            {disconnect.isPending && <Loader2Icon aria-hidden className="animate-spin" />}
            Disconnect
          </Button>
        </div>
      ) : (
        <>
          {arrivalError && <InlineError>{connectErrorMessage(arrivalError, "Notion")}</InlineError>}
          {error && <InlineError>{error}</InlineError>}
        </>
      )}

      <StepFooter onBack={() => goTo("telegram")}>
        {notion.connected ? (
          <Button onClick={() => goTo("goals")}>Looks right</Button>
        ) : (
          <>
            <Button variant="ghost" onClick={() => goTo("goals")}>
              Skip for now
            </Button>
            <Button onClick={connect} disabled={pending}>
              {pending && <Loader2Icon aria-hidden className="animate-spin" />}
              Connect Notion
            </Button>
          </>
        )}
      </StepFooter>
    </section>
  );
}
