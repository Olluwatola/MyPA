"use client";

import { ChevronLeftIcon, ChevronRightIcon } from "lucide-react";
import { useSearchParams } from "next/navigation";
import { useEffect, useRef, type ReactNode } from "react";
import { toast } from "sonner";

import { useSearchNavigate } from "@/lib/use-search-state";
import { cn } from "@/lib/utils";
import { AccountSection } from "./account-section";
import { BriefingSection } from "./briefing-section";
import { GoalSynthesisSection } from "./goal-synthesis-section";
import { HoursSection } from "./hours-section";
import { IntegrationsSection } from "./integrations-section";
import { NotificationsSection } from "./notifications-section";
import { PrivacySection } from "./privacy-section";

const PROVIDER_NAME: Record<string, string> = { google: "Google", notion: "Notion" };

function connectError(error: string, provider: string): string {
  const name = PROVIDER_NAME[provider] ?? "The account";
  if (error === "denied") return `${name} wasn't connected.`;
  if (error === "state") return "Connecting took too long or was interrupted. Try again.";
  return `${name} didn't finish connecting. Try again.`;
}

type Category = "connections" | "briefing" | "memory" | "account";

const CATEGORIES: { id: Category; label: string; sub: string }[] = [
  { id: "connections", label: "Connections", sub: "Email, Calendar, Telegram, Notion" },
  { id: "briefing", label: "Briefing & alerts", sub: "Morning briefing and what we send" },
  { id: "memory", label: "Memory", sub: "What MyPA has learned" },
  { id: "account", label: "Account", sub: "Email, password, sign out" },
];

function pane(category: Category): ReactNode {
  switch (category) {
    case "connections":
      return <IntegrationsSection />;
    case "briefing":
      // "Briefing & alerts" merges the schedule and the Telegram toggles into one screen.
      return (
        <div className="flex flex-col gap-8">
          <BriefingSection />
          <HoursSection />
          <NotificationsSection />
        </div>
      );
    case "memory":
      return <PrivacySection />;
    case "account":
      return <AccountSection />;
  }
}

/**
 * Settings body. A category nav replaces the old single scroll: a left rail + content pane on
 * desktop, an index list that drills into a screen on mobile. The pane is rendered once (the
 * section components carry fixed element ids, so a second instance would duplicate them); only the
 * nav is drawn twice. The active category lives in `?section=` so Back closes a mobile drill-in and
 * the OAuth callback (return_to=settings) can land on Connections.
 *
 * Those callbacks come back with `connected` or `integration_error` in the URL: shown once as a
 * toast, then cleaned out of the address.
 */
export function SettingsView() {
  const searchParams = useSearchParams();
  const navigate = useSearchNavigate();

  const connected = searchParams.get("connected");
  const integrationError = searchParams.get("integration_error");
  const provider = searchParams.get("provider");
  const shown = useRef(false);
  useEffect(() => {
    if (shown.current || (!connected && !integrationError)) return;
    shown.current = true;
    if (connected) toast.success(`${PROVIDER_NAME[connected] ?? "Account"} connected`);
    else if (integrationError) toast.error(connectError(integrationError, provider ?? ""));
    navigate({ connected: null, integration_error: null, provider: null }, "replace");
  }, [connected, integrationError, provider, navigate]);

  const section = CATEGORIES.find((c) => c.id === searchParams.get("section"))?.id ?? null;
  const active: Category = section ?? "connections";

  return (
    <div className="mx-auto w-full max-w-4xl px-4 py-4 md:py-8">
      {section !== null && (
        <button
          onClick={() => navigate({ section: null }, "push")}
          className="-ml-1 mb-5 flex items-center gap-1 text-sm font-medium text-accent-ink md:hidden"
        >
          <ChevronLeftIcon aria-hidden className="size-4" />
          Settings
        </button>
      )}

      <div className={cn(section !== null && "hidden md:block")}>
        <h1 className="font-serif text-title font-medium">Settings</h1>
        <div className="mt-6 empty:hidden">
          <GoalSynthesisSection />
        </div>
      </div>

      <div className="md:mt-8 md:flex md:gap-10">
        {/* Mobile: the index list. */}
        <nav
          aria-label="Settings sections"
          className={cn("mt-6 md:hidden", section !== null && "hidden")}
        >
          <ul className="overflow-hidden rounded-lg border border-border bg-surface">
            {CATEGORIES.map((c) => (
              <li key={c.id}>
                <button
                  onClick={() => navigate({ section: c.id }, "push")}
                  className="flex w-full items-center justify-between gap-3 border-b border-border px-4 py-4 text-left last:border-b-0"
                >
                  <span className="flex min-w-0 flex-col">
                    <span className="text-sm font-medium text-ink">{c.label}</span>
                    <span className="truncate text-sm text-ink-2">{c.sub}</span>
                  </span>
                  <ChevronRightIcon aria-hidden className="size-4 shrink-0 text-ink-3" />
                </button>
              </li>
            ))}
          </ul>
        </nav>

        {/* Desktop: the rail, always shown. */}
        <nav aria-label="Settings sections" className="hidden shrink-0 md:flex md:w-56 md:flex-col md:gap-0.5">
          {CATEGORIES.map((c) => (
            <button
              key={c.id}
              onClick={() => navigate({ section: c.id }, "push")}
              aria-current={active === c.id ? "page" : undefined}
              className={cn(
                "flex flex-col gap-0.5 rounded-md px-3 py-2.5 text-left",
                active === c.id ? "bg-accent-soft" : "hover:bg-sunken",
              )}
            >
              <span className={cn("text-sm font-semibold", active === c.id ? "text-accent-ink" : "text-ink")}>
                {c.label}
              </span>
              <span className="text-xs text-ink-3">{c.sub}</span>
            </button>
          ))}
        </nav>

        {/* The content pane — rendered once. */}
        <div className={cn("min-w-0 md:flex-1", section === null && "hidden md:block")}>{pane(active)}</div>
      </div>
    </div>
  );
}
