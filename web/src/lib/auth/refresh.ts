import type { components } from "@/lib/api/schema";
import { apiOrigin } from "@/lib/api/url";
import { setAccessToken } from "./session";

type Token = components["schemas"]["Token"];

/**
 * - `token`: signed in; the new access token is stored.
 * - `signedOut`: the backend rejected the refresh cookie (4xx); the token is cleared.
 * - `offline`: the server couldn't be reached (the request failed, or a 5xx from the proxy). The
 *   session may well still be valid, so nothing is cleared — callers wait and try again instead
 *   of signing the user out (N-45).
 */
export type RefreshResult = { kind: "token"; token: string } | { kind: "signedOut" } | { kind: "offline" };

let inflight: Promise<RefreshResult> | null = null;

async function requestRefresh(): Promise<RefreshResult> {
  let response: Response;
  try {
    response = await fetch(`${apiOrigin()}/api/v1/refresh`, { method: "POST", credentials: "same-origin" });
  } catch {
    return { kind: "offline" };
  }
  if (response.status >= 500) return { kind: "offline" };
  if (!response.ok) {
    setAccessToken(null);
    return { kind: "signedOut" };
  }
  const token = ((await response.json()) as Token).access_token;
  setAccessToken(token);
  return { kind: "token", token };
}

/**
 * Trades the HttpOnly refresh cookie for a new access token.
 *
 * Single-flight: the backend rotates the refresh cookie on every call and blacklists the old one,
 * so two concurrent calls (StrictMode's double boot effect, or several queries hitting 401 at
 * once) would make the second one fail and log the user out. Everyone shares one request.
 */
export function refreshAccessToken(): Promise<RefreshResult> {
  inflight ??= requestRefresh().finally(() => {
    inflight = null;
  });
  return inflight;
}
