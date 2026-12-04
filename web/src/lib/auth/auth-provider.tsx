"use client";

import { onlineManager, useQueryClient, type QueryClient } from "@tanstack/react-query";
import { createContext, useCallback, useEffect, useMemo, useState, type ReactNode } from "react";

import { api } from "@/lib/api/client";
import { isNetworkError, unwrap } from "@/lib/api/errors";
import { queryKeys, STALE_TIME } from "@/lib/api/query-config";
import type { components } from "@/lib/api/schema";
import { refreshAccessToken } from "./refresh";
import { setAccessToken, setSessionExpiredHandler } from "./session";

export type User = components["schemas"]["UserRead"];

export type Session =
  | { status: "loading" }
  /** Boot couldn't reach the server, so it's unknown whether the user is signed in (N-45). */
  | { status: "offline" }
  | { status: "anonymous"; reason: "boot" | "logout" | "expired" }
  /** `onboarded` is the app gate: the user has entered the app (a `completed_at` is set),
   *  which is independent of whether goal synthesis has finished (plan: background synthesis). */
  | { status: "authenticated"; user: User; onboarded: boolean };

/** While boot is `offline`, it's retried when the browser comes back online and on this timer. */
export const BOOT_RETRY_MS = 10_000;

export type SignupValues = { firstName: string; lastName?: string; email: string; password: string };

export type AuthContextValue = {
  session: Session;
  login: (email: string, password: string) => Promise<void>;
  signup: (values: SignupValues) => Promise<void>;
  logout: () => Promise<void>;
  /** Called when the user leaves the wizard (Finish or "I'll finish later"), so the guard lets
   *  them into the app without waiting for a session refetch. */
  setOnboarded: () => void;
};

export const AuthContext = createContext<AuthContextValue | null>(null);

/** `/users/me` has no onboarding status, so both are fetched (in parallel, cached for later screens). */
async function loadSession(queryClient: QueryClient): Promise<Session> {
  const [user, onboarding] = await Promise.all([
    queryClient.fetchQuery({
      queryKey: queryKeys.me,
      queryFn: async () => unwrap(await api.GET("/api/v1/users/me")),
      staleTime: STALE_TIME.session,
    }),
    queryClient.fetchQuery({
      queryKey: queryKeys.onboardingStatus,
      queryFn: async () => unwrap(await api.GET("/api/v1/onboarding/status")),
      staleTime: STALE_TIME.session,
    }),
  ]);
  return { status: "authenticated", user, onboarded: onboarding.onboarding_completed_at != null };
}

async function bootSession(queryClient: QueryClient): Promise<Session> {
  const refreshed = await refreshAccessToken();
  if (refreshed.kind === "signedOut") return { status: "anonymous", reason: "boot" };
  if (refreshed.kind === "offline") {
    // onlineManager assumes "online" at page load and only reacts to online/offline events, so an
    // offline reload goes unnoticed. Tell it, so the offline banner shows and queries pause.
    if (!navigator.onLine) onlineManager.setOnline(false);
    return { status: "offline" };
  }
  try {
    return await loadSession(queryClient);
  } catch (error) {
    return isNetworkError(error) ? { status: "offline" } : { status: "anonymous", reason: "boot" };
  }
}

export function AuthProvider({ children }: { children: ReactNode }) {
  const queryClient = useQueryClient();
  const [session, setSession] = useState<Session>({ status: "loading" });
  const [bootAttempt, setBootAttempt] = useState(0);

  // PRD §6: the token is gone after a page load, so refresh silently before rendering any
  // authenticated route. StrictMode runs this twice in dev; refresh is single-flight and
  // fetchQuery dedupes, so the backend still sees one call of each.
  useEffect(() => {
    let active = true;
    bootSession(queryClient).then((next) => {
      if (active) setSession(next);
    });
    return () => {
      active = false;
    };
  }, [queryClient, bootAttempt]);

  // Offline at boot: try again once the browser is back online, and every BOOT_RETRY_MS in case
  // the network was fine and the server was down (no "online" event comes then).
  const offline = session.status === "offline";
  useEffect(() => {
    if (!offline) return;
    const retry = () => setBootAttempt((n) => n + 1);
    const unsubscribe = onlineManager.subscribe((online) => {
      if (online) retry();
    });
    const timer = setInterval(retry, BOOT_RETRY_MS);
    return () => {
      unsubscribe();
      clearInterval(timer);
    };
  }, [offline]);

  useEffect(() => {
    setSessionExpiredHandler(() => {
      queryClient.clear();
      setSession({ status: "anonymous", reason: "expired" });
    });
    return () => setSessionExpiredHandler(null);
  }, [queryClient]);

  const login = useCallback(
    async (email: string, password: string) => {
      const result = await api.POST("/api/v1/login", {
        body: { username: email, password, scope: "" },
        headers: { "Content-Type": "application/x-www-form-urlencoded" },
      });
      setAccessToken(unwrap(result).access_token);
      setSession(await loadSession(queryClient));
    },
    [queryClient],
  );

  const signup = useCallback(
    async ({ firstName, lastName, email, password }: SignupValues) => {
      unwrap(
        await api.POST("/api/v1/register", {
          body: {
            first_name: firstName,
            last_name: lastName || undefined,
            email,
            password,
            timezone: Intl.DateTimeFormat().resolvedOptions().timeZone,
          },
        }),
      );
      // /register doesn't sign in.
      await login(email, password);
    },
    [login],
  );

  const logout = useCallback(async () => {
    // Clear locally even if the request fails: the user asked to be signed out.
    await api.POST("/api/v1/logout").catch(() => undefined);
    setAccessToken(null);
    queryClient.clear();
    setSession({ status: "anonymous", reason: "logout" });
  }, [queryClient]);

  const setOnboarded = useCallback(() => {
    setSession((current) => (current.status === "authenticated" ? { ...current, onboarded: true } : current));
  }, []);

  const value = useMemo(
    () => ({ session, login, signup, logout, setOnboarded }),
    [session, login, signup, logout, setOnboarded],
  );

  return <AuthContext value={value}>{children}</AuthContext>;
}
