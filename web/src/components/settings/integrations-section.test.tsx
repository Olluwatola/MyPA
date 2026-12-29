import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { components } from "@/lib/api/schema";
import { leaveAppFor } from "@/lib/browser";
import type { NotificationSettings } from "@/lib/settings/queries";
import { renderWithProviders } from "@/test/render";
import { API, server } from "@/test/server";
import { IntegrationsSection } from "./integrations-section";

vi.mock("@/lib/browser", () => ({ leaveAppFor: vi.fn() }));

type IntegrationStatus = components["schemas"]["IntegrationStatusRead"];

const sent = new Map<string, unknown[]>();
afterEach(() => sent.clear());
function record(key: string, value: unknown) {
  sent.set(key, [...(sent.get(key) ?? []), value]);
}

function notConnected(): IntegrationStatus {
  return {
    email: { connected: false, needs_reconnect: false },
    calendar: { connected: false, needs_reconnect: false },
    telegram: { connected: false },
    notion: { connected: false, shared_page_count: 0, needs_reconnect: false },
  };
}

const GOOGLE_URL = "https://accounts.google.com/o/oauth2/v2/auth?state=test";

function serve(status: IntegrationStatus, notifications?: Partial<NotificationSettings>) {
  const notif: NotificationSettings = {
    briefing: true,
    scouring: false,
    telegram_linked: status.telegram.connected,
    telegram_health: null,
    ...notifications,
  };
  server.use(
    http.get(`${API}/integrations/status`, () => HttpResponse.json(status)),
    http.get(`${API}/notifications/settings`, () => HttpResponse.json(notif)),
    http.get(`${API}/integrations/google/connect`, ({ request }) => {
      record("GET /integrations/google/connect", new URL(request.url).search);
      return HttpResponse.json({ authorize_url: GOOGLE_URL });
    }),
    http.delete(`${API}/integrations/google/:type`, ({ params }) => {
      record("DELETE /integrations/google", params.type);
      return HttpResponse.json({ status: "disconnected" });
    }),
    http.delete(`${API}/integrations/notion`, () => {
      record("DELETE /integrations/notion", null);
      return HttpResponse.json({ status: "disconnected" });
    }),
  );
}

describe("IntegrationsSection", () => {
  it("connects Google by redirecting to the consent screen with return_to=settings", async () => {
    serve(notConnected());
    renderWithProviders(<IntegrationsSection />);

    const emailRow = await screen.findByRole("group", { name: "Email" });
    await userEvent.click(within(emailRow).getByRole("button", { name: "Connect" }));

    await waitFor(() => expect(leaveAppFor).toHaveBeenCalledWith(GOOGLE_URL));
    expect(sent.get("GET /integrations/google/connect")).toEqual(["?return_to=settings"]);
  });

  it("disconnects email behind a confirm dialog", async () => {
    const google = { connected: true, account: "ada@example.com", connected_at: null, needs_reconnect: false };
    serve({ ...notConnected(), email: google, calendar: google });
    renderWithProviders(<IntegrationsSection />);

    expect(await screen.findByText("ada@example.com")).toBeInTheDocument();
    await userEvent.click(screen.getAllByRole("button", { name: "Disconnect" })[0]);
    await userEvent.click(await screen.findByRole("button", { name: "Disconnect email" }));

    await waitFor(() => expect(sent.get("DELETE /integrations/google")).toEqual(["email"]));
  });

  it("shows the Notion shared-pages line and the manage-in-Notion reminder", async () => {
    serve({ ...notConnected(), notion: { connected: true, workspace_name: "Ada's", shared_page_count: 7, needs_reconnect: false } });
    renderWithProviders(<IntegrationsSection />);

    expect(
      await screen.findByText(/MyPA can read 7 pages — the ones you shared and the pages inside them\./),
    ).toBeInTheDocument();
    expect(screen.getByText(/share or unshare pages in Notion/)).toBeInTheDocument();
  });

  it("shows the Reconnect-required badge when Telegram's channel health is unhealthy", async () => {
    serve(
      { ...notConnected(), telegram: { connected: true, linked_at: null } },
      { telegram_linked: true, telegram_health: { healthy: false, consecutive_failures: 3, last_failure_at: null } },
    );
    renderWithProviders(<IntegrationsSection />);

    expect(await screen.findByText("Reconnect required")).toBeInTheDocument();
  });

  it("shows the Reconnect-required badge on a Google row whose token the provider rejected", async () => {
    const dead = { connected: true, account: "ada@example.com", connected_at: null, needs_reconnect: true };
    serve({ ...notConnected(), email: dead });
    renderWithProviders(<IntegrationsSection />);

    const emailRow = await screen.findByRole("group", { name: "Email" });
    expect(within(emailRow).getByText("Reconnect required")).toBeInTheDocument();
    expect(within(emailRow).queryByText("ada@example.com")).not.toBeInTheDocument();
  });

  it("shows the Reconnect-required badge on the Notion row when needs_reconnect is set", async () => {
    serve({
      ...notConnected(),
      notion: { connected: true, workspace_name: "Ada's", shared_page_count: 2, needs_reconnect: true },
    });
    renderWithProviders(<IntegrationsSection />);

    const notionRow = await screen.findByRole("group", { name: "Notion" });
    expect(within(notionRow).getByText("Reconnect required")).toBeInTheDocument();
  });

  it("shows plain 'Connected' for a healthy linked Telegram", async () => {
    serve(
      { ...notConnected(), telegram: { connected: true, linked_at: null } },
      { telegram_linked: true, telegram_health: { healthy: true, consecutive_failures: 0, last_failure_at: null } },
    );
    renderWithProviders(<IntegrationsSection />);

    const telegramRow = await screen.findByRole("group", { name: "Telegram" });
    expect(within(telegramRow).getByText("Connected")).toBeInTheDocument();
    expect(screen.queryByText("Reconnect required")).not.toBeInTheDocument();
  });

  it("reconnects a dead Google connection without disconnecting first", async () => {
    const dead = { connected: true, account: "ada@example.com", connected_at: null, needs_reconnect: true };
    serve({ ...notConnected(), email: dead });
    renderWithProviders(<IntegrationsSection />);

    const emailRow = await screen.findByRole("group", { name: "Email" });
    await userEvent.click(within(emailRow).getByRole("button", { name: "Reconnect" }));

    await waitFor(() => expect(leaveAppFor).toHaveBeenCalledWith(GOOGLE_URL));
    expect(within(emailRow).getByRole("button", { name: "Disconnect" })).toBeInTheDocument();
    expect(sent.get("DELETE /integrations/google")).toBeUndefined();
  });
});
