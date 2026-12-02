import type { Metadata } from "next";
import { Suspense } from "react";

import { SettingsRowsSkeleton, SettingsSection } from "@/components/settings/section";
import { SettingsView } from "@/components/settings/settings-view";

export const metadata: Metadata = { title: "Settings · MyPA" };

function SettingsSkeleton() {
  return (
    <div className="mx-auto flex w-full max-w-2xl flex-col gap-8 px-4 py-4 md:py-8">
      <SettingsSection id="integrations" title="Integrations">
        <SettingsRowsSkeleton rows={4} />
      </SettingsSection>
    </div>
  );
}

// Suspense: SettingsView reads the OAuth-callback params from the URL (useSearchParams).
export default function SettingsPage() {
  return (
    <Suspense fallback={<SettingsSkeleton />}>
      <SettingsView />
    </Suspense>
  );
}
