import type { Page, Route } from "@playwright/test";

import type { components } from "../src/lib/api/schema";

type IntegrationStatus = components["schemas"]["IntegrationStatusRead"];
type OnboardingStatus = components["schemas"]["OnboardingStatusRead"];

export const GOOGLE_CONSENT_URL = "https://accounts.google.com/o/oauth2/v2/auth?state=e2e";

const google = { connected: true, account: "ada@example.com", connected_at: "2026-10-04T09:00:00Z", needs_reconnect: false };

export const integrations = {
  none: (): IntegrationStatus => ({
    email: { connected: false, needs_reconnect: false },
    calendar: { connected: false, needs_reconnect: false },
    telegram: { connected: false },
    notion: { connected: false, shared_page_count: 0, needs_reconnect: false },
  }),
  google: (): IntegrationStatus => ({ ...integrations.none(), email: google, calendar: google }),
};

/** What the mocked backend currently holds. Tests change it to simulate the inbox read finishing. */
export type MockState = {
  integrations: IntegrationStatus;
  status: OnboardingStatus;
  /** Bodies POSTed to /onboarding/goals. */
  submitted: unknown[];
};

function json(route: Route, body: unknown, status = 200) {
  return route.fulfill({ status, contentType: "application/json", body: JSON.stringify(body) });
}

/** Mocks every `/api/v1` call in the browser: a signed-in user part-way through onboarding. */
export async function mockApi(page: Page, initial: Partial<MockState> = {}): Promise<MockState> {
  const state: MockState = {
    integrations: integrations.none(),
    status: { onboarding_status: "not_started", onboarding_suggested_goals: null },
    submitted: [],
    ...initial,
  };

  await page.route("**/api/v1/**", async (route) => {
    const request = route.request();
    const path = new URL(request.url()).pathname.replace("/api/v1", "");
    const key = `${request.method()} ${path}`;

    switch (key) {
      case "POST /refresh":
        return json(route, { access_token: "e2e-token", token_type: "bearer" });
      case "GET /users/me":
        return json(route, {
          id: "0199a0c0-0000-7000-8000-000000000001",
          first_name: "Ada",
          last_name: "Lovelace",
          email: "ada@example.com",
          timezone: "Europe/London",
          is_superuser: false,
        });
      case "GET /onboarding/status":
        return json(route, state.status);
      case "GET /integrations/status":
        return json(route, state.integrations);
      case "GET /integrations/google/connect":
        return json(route, { authorize_url: GOOGLE_CONSENT_URL });
      case "GET /telegram/link":
        return json(route, { deep_link_url: "https://t.me/MyPABot?start=e2e-token" });
      case "GET /goals":
        return json(route, { data: [], total_count: 0, has_more: false, page: 1, items_per_page: 1 });
      case "POST /onboarding/goals":
        state.submitted.push(request.postDataJSON());
        state.status = { onboarding_status: "completed", onboarding_suggested_goals: null };
        return json(route, [], 201);
      default:
        return json(route, { detail: `Not mocked: ${key}` }, 404);
    }
  });

  await page.route("https://accounts.google.com/**", (route) =>
    route.fulfill({ contentType: "text/html", body: "<h1>Google consent (mock)</h1>" }),
  );

  return state;
}
