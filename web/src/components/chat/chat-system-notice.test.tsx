import { screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { googleConnected, notConnected, serveOnboarding } from "@/test/onboarding-server";
import { renderWithProviders } from "@/test/render";
import { ChatSystemNotice } from "./chat-system-notice";

describe("ChatSystemNotice", () => {
  it("shows the goals-ready line when synthesis is ready", async () => {
    serveOnboarding({ integrations: googleConnected(), status: "ready" });
    renderWithProviders(<ChatSystemNotice />);

    expect(await screen.findByText(/Your suggested goals are ready/)).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Review in Settings" })).toHaveAttribute("href", "/settings");
  });

  it("shows the disconnect line when a token has died, not the goals line", async () => {
    const integrations = notConnected();
    integrations.email = { connected: true, needs_reconnect: true };
    serveOnboarding({ integrations, status: "completed" });
    renderWithProviders(<ChatSystemNotice />);

    expect(await screen.findByText(/Gmail disconnected/)).toBeInTheDocument();
    expect(screen.queryByText(/suggested goals are ready/)).not.toBeInTheDocument();
  });

  it("renders nothing when all is well", () => {
    serveOnboarding({ integrations: googleConnected(), status: "completed" });
    const { container } = renderWithProviders(<ChatSystemNotice />);

    expect(container).toBeEmptyDOMElement();
  });
});
