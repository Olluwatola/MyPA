"use client";

import { useSearchParams } from "next/navigation";
import { useEffect, useRef } from "react";
import { toast } from "sonner";

import { LogoutButton } from "@/components/logout-button";
import { useSearchNavigate } from "@/lib/use-search-state";
import { BriefingSection } from "./briefing-section";
import { IntegrationsSection } from "./integrations-section";
import { NotificationsSection } from "./notifications-section";
import { SettingsSection } from "./section";

const PROVIDER_NAME: Record<string, string> = { google: "Google", notion: "Notion" };

function connectError(error: string, provider: string): string {
  const name = PROVIDER_NAME[provider] ?? "The account";
  if (error === "denied") return `${name} wasn't connected.`;
  if (error === "state") return "Connecting took too long or was interrupted. Try again.";
  return `${name} didn't finish connecting. Try again.`;
}

/**
 * Settings page body. The OAuth callbacks (return_to=settings) come back here with `connected` or
 * `integration_error` in the URL: shown once as a toast, then cleaned out of the address.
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

  return (
    <div className="mx-auto flex w-full max-w-2xl flex-col gap-8 px-4 py-4 md:py-8">
      <h1 className="hidden font-serif text-title font-medium md:block">Settings</h1>
      <IntegrationsSection />
      <NotificationsSection />
      <BriefingSection />
      <SettingsSection id="account" title="Account">
        <LogoutButton />
      </SettingsSection>
    </div>
  );
}
