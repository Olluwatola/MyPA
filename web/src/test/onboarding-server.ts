import { http, HttpResponse } from "msw";

import type { components } from "@/lib/api/schema";
import { API, server } from "./server";

type IntegrationStatus = components["schemas"]["IntegrationStatusRead"];
type OnboardingStatus = components["schemas"]["OnboardingStatusRead"];
type SuggestedGoal = components["schemas"]["SuggestedGoal"];

export const GOOGLE_AUTHORIZE_URL = "https://accounts.google.com/o/oauth2/v2/auth?state=test";
export const NOTION_AUTHORIZE_URL = "https://api.notion.com/v1/oauth/authorize?state=test";

/** An in-memory stand-in for the onboarding + integrations routes. Tests change it mid-test. */
export const onboardingDb = {
  integrations: notConnected(),
  status: { onboarding_status: "not_started" } as OnboardingStatus,
  emailGoalCount: 0,
  linksMinted: 0,
  /** Request bodies / query strings the app sent, by "METHOD /path". */
  sent: new Map<string, unknown[]>(),
};

export function notConnected(): IntegrationStatus {
  return {
    email: { connected: false, needs_reconnect: false },
    calendar: { connected: false, needs_reconnect: false },
    telegram: { connected: false },
    notion: { connected: false, shared_page_count: 0, needs_reconnect: false },
  };
}

export function googleConnected(): IntegrationStatus {
  const google = { connected: true, account: "ada@example.com", connected_at: "2026-10-04T09:00:00Z", needs_reconnect: false };
  return { ...notConnected(), email: google, calendar: google };
}

export function sent(key: string): unknown[] {
  return onboardingDb.sent.get(key) ?? [];
}

function record(key: string, value: unknown) {
  onboardingDb.sent.set(key, [...sent(key), value]);
}

export function setStatus(onboarding_status: OnboardingStatus["onboarding_status"], suggestions?: SuggestedGoal[]) {
  onboardingDb.status = { onboarding_status, onboarding_suggested_goals: suggestions ?? null };
}

export function serveOnboarding({
  integrations = notConnected(),
  status = "not_started",
  suggestions,
  emailGoalCount = 0,
}: {
  integrations?: IntegrationStatus;
  status?: OnboardingStatus["onboarding_status"];
  suggestions?: SuggestedGoal[];
  emailGoalCount?: number;
} = {}) {
  onboardingDb.integrations = integrations;
  onboardingDb.emailGoalCount = emailGoalCount;
  onboardingDb.linksMinted = 0;
  onboardingDb.sent = new Map();
  setStatus(status, suggestions);

  server.use(
    http.get(`${API}/onboarding/status`, () => HttpResponse.json(onboardingDb.status)),
    http.get(`${API}/integrations/status`, () => HttpResponse.json(onboardingDb.integrations)),
    http.get(`${API}/integrations/google/connect`, ({ request }) => {
      record("GET /integrations/google/connect", new URL(request.url).search);
      return HttpResponse.json({ authorize_url: GOOGLE_AUTHORIZE_URL });
    }),
    http.get(`${API}/integrations/notion/connect`, ({ request }) => {
      record("GET /integrations/notion/connect", new URL(request.url).search);
      return HttpResponse.json({ authorize_url: NOTION_AUTHORIZE_URL });
    }),
    http.delete(`${API}/integrations/notion`, () => {
      record("DELETE /integrations/notion", null);
      onboardingDb.integrations = {
        ...onboardingDb.integrations,
        notion: { connected: false, shared_page_count: 0, needs_reconnect: false },
      };
      return HttpResponse.json({ status: "disconnected" });
    }),
    http.get(`${API}/telegram/link`, () => {
      onboardingDb.linksMinted += 1;
      return HttpResponse.json({ deep_link_url: `https://t.me/MyPABot?start=token-${onboardingDb.linksMinted}` });
    }),
    http.get(`${API}/goals`, ({ request }) => {
      record("GET /goals", new URL(request.url).search);
      return HttpResponse.json({
        data: [],
        total_count: onboardingDb.emailGoalCount,
        has_more: false,
        page: 1,
        items_per_page: 1,
      });
    }),
    http.post(`${API}/onboarding/run`, () => {
      record("POST /onboarding/run", null);
      setStatus("pending");
      return HttpResponse.json(onboardingDb.status, { status: 202 });
    }),
    http.post(`${API}/onboarding/proceed`, () => {
      record("POST /onboarding/proceed", null);
      // Enters the app without touching the synthesis status.
      return HttpResponse.json({ ...onboardingDb.status, onboarding_completed_at: "2026-11-30T09:00:00Z" });
    }),
    http.post(`${API}/onboarding/goals`, async ({ request }) => {
      record("POST /onboarding/goals", await request.json());
      setStatus("completed");
      return HttpResponse.json([], { status: 201 });
    }),
  );
}
