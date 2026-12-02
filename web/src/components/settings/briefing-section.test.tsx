import { fireEvent, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { afterEach, describe, expect, it } from "vitest";

import type { components } from "@/lib/api/schema";
import { renderWithProviders } from "@/test/render";
import { API, server } from "@/test/server";
import { BriefingSection } from "./briefing-section";

type BriefingSettings = components["schemas"]["BriefingSettingsRead"];

const patches: unknown[] = [];
afterEach(() => (patches.length = 0));

function serve(settings: Partial<BriefingSettings> = {}) {
  const data: BriefingSettings = {
    briefing_enabled: true,
    briefing_time: "07:00:00",
    timezone: "Europe/London",
    briefing_telegram_enabled: true,
    next_briefing_at: "2026-12-03T07:00:00Z",
    ...settings,
  };
  server.use(
    http.get(`${API}/briefing/settings`, () => HttpResponse.json(data)),
    http.patch(`${API}/briefing/settings`, async ({ request }) => {
      const body = (await request.json()) as Partial<BriefingSettings>;
      patches.push(body);
      return HttpResponse.json({ ...data, ...body });
    }),
  );
}

describe("BriefingSection", () => {
  it("shows the current time and next briefing", async () => {
    serve();
    renderWithProviders(<BriefingSection />);

    expect(await screen.findByLabelText("Time")).toHaveValue("07:00");
    expect(screen.getByText(/Next briefing:/)).toBeInTheDocument();
  });

  it("patches briefing_enabled when the switch is toggled off", async () => {
    serve();
    renderWithProviders(<BriefingSection />);

    await userEvent.click(await screen.findByRole("switch", { name: "Send me a morning briefing" }));

    await waitFor(() => expect(patches).toEqual([{ briefing_enabled: false }]));
  });

  it("patches briefing_time when the time changes", async () => {
    serve();
    renderWithProviders(<BriefingSection />);

    fireEvent.change(await screen.findByLabelText("Time"), { target: { value: "08:30" } });

    await waitFor(() => expect(patches).toEqual([{ briefing_time: "08:30" }]));
  });

  it("patches the timezone when a different zone is picked", async () => {
    serve();
    renderWithProviders(<BriefingSection />);

    await userEvent.selectOptions(await screen.findByLabelText("Time zone"), "America/New_York");

    await waitFor(() => expect(patches).toEqual([{ timezone: "America/New_York" }]));
  });

  it("hides the next-briefing line when briefings are off", async () => {
    serve({ briefing_enabled: false });
    renderWithProviders(<BriefingSection />);

    await screen.findByRole("switch", { name: "Send me a morning briefing" });
    expect(screen.queryByText(/Next briefing:/)).not.toBeInTheDocument();
  });
});
