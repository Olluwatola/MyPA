import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import { googleConnected, sent, serveOnboarding } from "@/test/onboarding-server";
import { renderWithProviders } from "@/test/render";
import { GoalSynthesisSection } from "./goal-synthesis-section";

describe("GoalSynthesisSection", () => {
  it("renders nothing once synthesis is confirmed (completed)", async () => {
    serveOnboarding({ integrations: googleConnected(), status: "completed" });
    const { container } = renderWithProviders(<GoalSynthesisSection />);

    await waitFor(() => expect(container).toBeEmptyDOMElement());
  });

  it("tells the user synthesis is still running while pending", async () => {
    serveOnboarding({ integrations: googleConnected(), status: "pending" });
    renderWithProviders(<GoalSynthesisSection />);

    expect(await screen.findByText(/Still reading your recent email/)).toBeInTheDocument();
  });

  it("saves the ticked suggestions, then hides itself", async () => {
    serveOnboarding({
      integrations: googleConnected(),
      status: "ready",
      suggestions: [{ title: "Hire a designer" }],
    });
    renderWithProviders(<GoalSynthesisSection />);

    await userEvent.click(await screen.findByRole("checkbox", { name: /Hire a designer/ }));
    await userEvent.click(screen.getByRole("button", { name: "Save goals" }));

    await waitFor(() =>
      expect(sent("POST /onboarding/goals")).toEqual([
        { checked_suggestions: [{ title: "Hire a designer" }], additional_goals: [] },
      ]),
    );
    // Completing flips status to completed; the section refetches and disappears.
    await waitFor(() => expect(screen.queryByText("Goal synthesis")).not.toBeInTheDocument());
  });
});
