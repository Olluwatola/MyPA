import { fireEvent, screen, waitFor } from "@testing-library/react";
import { http, HttpResponse } from "msw";
import { describe, expect, it } from "vitest";

import type { components } from "@/lib/api/schema";
import { API, server } from "@/test/server";
import { renderWithProviders } from "@/test/render";
import { InterruptCard } from "./interrupt-card";

type MessageRead = components["schemas"]["MessageRead"];

function interrupt(multiselect: boolean): MessageRead {
  return {
    id: "0199a0c0-0000-7000-8000-0000000000aa",
    seq: 1,
    conversation_id: "0199a0c0-0000-7000-8000-0000000000bb",
    role: "assistant",
    type: "interrupt",
    channel: "telegram",
    content: "Which should I start with?",
    options: [
      { id: "1", label: "The deck", source_refs: [] },
      { id: "2", label: "The invoice", source_refs: [] },
    ],
    payload: { multiselect },
    created_at: "2026-12-01T09:00:00Z",
  } as MessageRead;
}

/** Captures the POST body and replies success, so a test can assert what was sent. */
function captureAnswer(): { body: () => Record<string, unknown> | undefined } {
  let sent: Record<string, unknown> | undefined;
  server.use(
    http.post(`${API}/feed/:id/response`, async ({ request }) => {
      sent = (await request.json()) as Record<string, unknown>;
      return HttpResponse.json({ accepted: true, message: interrupt(false) });
    }),
  );
  return { body: () => sent };
}

describe("InterruptCard", () => {
  it("sends the chosen option id for a single-answer question", async () => {
    const captured = captureAnswer();
    renderWithProviders(<InterruptCard message={interrupt(false)} />);

    fireEvent.click(screen.getByRole("radio", { name: "The invoice" }));
    fireEvent.click(screen.getByRole("button", { name: /send/i }));

    await waitFor(() => expect(captured.body()).toEqual({ option_id: "2" }));
    expect(await screen.findByText(/answer sent/i)).toBeInTheDocument();
  });

  it("sends free text when the user types their own single answer", async () => {
    const captured = captureAnswer();
    renderWithProviders(<InterruptCard message={interrupt(false)} />);

    fireEvent.change(screen.getByLabelText("Your own answer"), { target: { value: "neither, do laundry" } });
    fireEvent.click(screen.getByRole("button", { name: /send/i }));

    await waitFor(() => expect(captured.body()).toEqual({ text: "neither, do laundry" }));
  });

  it("sends the checked ids (and free text) for a multi-select question", async () => {
    const captured = captureAnswer();
    renderWithProviders(<InterruptCard message={interrupt(true)} />);

    fireEvent.click(screen.getByRole("checkbox", { name: "The deck" }));
    fireEvent.click(screen.getByRole("checkbox", { name: "The invoice" }));
    fireEvent.change(screen.getByLabelText("Your own answer"), { target: { value: "and call Sam" } });
    fireEvent.click(screen.getByRole("button", { name: /send/i }));

    await waitFor(() => expect(captured.body()).toEqual({ option_ids: ["1", "2"], text: "and call Sam" }));
  });

  it("disables Send until something is chosen or typed", () => {
    renderWithProviders(<InterruptCard message={interrupt(false)} />);
    expect(screen.getByRole("button", { name: /send/i })).toBeDisabled();
  });

  it("shows the answered state for an already-resolved interrupt", () => {
    const resolved = { ...interrupt(false), resolved_at: "2026-12-01T09:05:00Z", resolved_option_id: "1" };
    renderWithProviders(<InterruptCard message={resolved} />);
    expect(screen.getByText(/answer sent/i)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /send/i })).not.toBeInTheDocument();
  });
});
