import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { afterEach, describe, expect, it } from "vitest";

import type { NotificationSettings } from "@/lib/settings/queries";
import { renderWithProviders } from "@/test/render";
import { API, server } from "@/test/server";
import { NotificationsSection } from "./notifications-section";

const patches: unknown[] = [];
afterEach(() => (patches.length = 0));

function serve(settings: Partial<NotificationSettings>) {
  const data: NotificationSettings = {
    briefing: true,
    scouring: false,
    telegram_linked: true,
    telegram_health: { healthy: true, consecutive_failures: 0, last_failure_at: null },
    ...settings,
  };
  server.use(
    http.get(`${API}/notifications/settings`, () => HttpResponse.json(data)),
    http.patch(`${API}/notifications/settings`, async ({ request }) => {
      const body = (await request.json()) as Record<string, boolean>;
      patches.push(body);
      return HttpResponse.json({ ...data, ...body });
    }),
  );
}

describe("NotificationsSection", () => {
  it("sends the flipped type in the PATCH body", async () => {
    serve({ briefing: true });
    renderWithProviders(<NotificationsSection />);

    const briefing = await screen.findByRole("switch", { name: "Morning briefing" });
    await userEvent.click(briefing);

    await waitFor(() => expect(patches).toEqual([{ briefing: false }]));
  });

  it("disables the toggles with guidance when Telegram is unlinked", async () => {
    serve({ telegram_linked: false, telegram_health: null });
    renderWithProviders(<NotificationsSection />);

    expect(await screen.findByRole("switch", { name: "Morning briefing" })).toBeDisabled();
    expect(screen.getByRole("switch", { name: "Free-time suggestions" })).toBeDisabled();
    expect(screen.getByText(/Connect Telegram under Integrations above to turn these on/)).toBeInTheDocument();
  });

  it("warns when the Telegram channel is unhealthy", async () => {
    serve({ telegram_linked: true, telegram_health: { healthy: false, consecutive_failures: 5, last_failure_at: null } });
    renderWithProviders(<NotificationsSection />);

    expect(await screen.findByText(/Telegram isn't receiving messages\. Reconnect it under Integrations above\./)).toBeInTheDocument();
  });
});
