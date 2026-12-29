import type { ReactNode } from "react";

// The sign-in card without the sign-in gate: a password link must open for someone already signed in.
export default function ResetLayout({ children }: { children: ReactNode }) {
  return (
    <main className="flex min-h-dvh flex-col items-center justify-center px-4 py-12">
      <div className="w-full max-w-sm">
        <p className="mb-8 text-center font-serif text-display font-medium">MyPA</p>
        {children}
      </div>
    </main>
  );
}
