import type { ReactNode } from "react";

import { TabBar } from "@/components/tab-bar";

export function AppShell({ children }: { children: ReactNode }) {
  return (
    <div className="flex h-dvh flex-col">
      <TabBar />
      <main className="flex min-h-0 flex-1 flex-col overflow-y-auto pb-tab-bar md:pb-0">{children}</main>
    </div>
  );
}
