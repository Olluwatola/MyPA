"use client";

import { useRouter } from "next/navigation";
import { Suspense, useEffect } from "react";

import { OnboardingSkeleton, OnboardingWizard } from "@/components/onboarding/onboarding-wizard";
import { ShellSkeleton } from "@/components/shell-skeleton";
import { guardRedirect } from "@/lib/auth/redirects";
import { useSession } from "@/lib/auth/use-session";

// Full screen, no tab bar (PRD §5.2). Suspense because the wizard reads its step from the URL.
export default function OnboardingPage() {
  const session = useSession();
  const router = useRouter();
  const redirect = guardRedirect(session, "onboarding", "/onboarding");

  useEffect(() => {
    if (redirect) router.replace(redirect);
  }, [redirect, router]);

  if (session.status !== "authenticated" || redirect) return <ShellSkeleton />;

  return (
    <Suspense
      fallback={
        <main className="mx-auto w-full max-w-lg px-4 py-10">
          <OnboardingSkeleton />
        </main>
      }
    >
      <OnboardingWizard />
    </Suspense>
  );
}
