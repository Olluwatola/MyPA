import { fireEvent, screen, waitFor } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import type { Message } from "@/lib/chat/queries";
import { serveChat, sentBodies } from "@/test/chat-server";
import { renderWithProviders } from "@/test/render";
import { user } from "@/test/server";
import { MessageList } from "./message-list";

const TZ = user.timezone;

function msg(overrides: Partial<Message>): Message {
  return {
    id: overrides.id ?? "m-1",
    seq: overrides.seq ?? 1,
    conversation_id: "c1",
    role: "assistant",
    type: "text",
    channel: "in_app",
    content: "hello",
    created_at: "2026-12-01T09:02:00Z",
    ...overrides,
  };
}

function render(messages: Message[]) {
  return renderWithProviders(<MessageList messages={messages} timeZone={TZ} />);
}

describe("MessageList — message types", () => {
  it("renders assistant and user text bubbles with their own metadata", () => {
    render([
      msg({ id: "a", role: "assistant", content: "Moved to Thursday." }),
      msg({ id: "b", role: "user", content: "Keep Wednesday", created_at: "2026-12-01T09:10:00Z" }),
    ]);
    expect(screen.getByText("Moved to Thursday.")).toBeInTheDocument();
    expect(screen.getByLabelText(/^MyPA, 9:02\sAM: Moved to Thursday\.$/)).toBeInTheDocument();
    expect(screen.getByLabelText(/^You, 9:10\sAM: Keep Wednesday$/)).toBeInTheDocument();
  });

  it("renders a briefing as a card with its date, changes, source links and direction pills", () => {
    render([
      msg({
        id: "br",
        type: "briefing",
        content: "Two things changed.",
        payload: {
          what_changed: [{ text: "Sarah moved the review.", source_refs: [{ kind: "task", id: "t-9" }] }],
          quiet_day: false,
          changes_since: "2026-12-01T00:00:00Z",
          calendar_status: "ok",
          calendar: [],
        },
        options: [{ id: "1", label: "Yes, move it", source_refs: [] }],
      }),
    ]);
    expect(screen.getByRole("heading", { name: /December/ })).toBeInTheDocument();
    expect(screen.getByText("Sarah moved the review.")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: /Task/ })).toHaveAttribute("href", "/tasks?task=t-9");
    expect(screen.getByRole("button", { name: "Reply: Yes, move it" })).toBeInTheDocument();
  });

  it("gives an interrupt a bubble, selectable pills and a free-text box", () => {
    render([
      msg({
        id: "iq",
        type: "interrupt",
        content: "Which first?",
        payload: { multiselect: false },
        options: [
          { id: "1", label: "The deck", source_refs: [] },
          { id: "2", label: "The invoice", source_refs: [] },
        ],
      }),
    ]);
    expect(screen.getByText("Which first?")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Reply: The deck" })).toBeInTheDocument();
    expect(screen.getByLabelText("Your own answer")).toBeInTheDocument();
  });

  it("renders scouring pills with Rest last", () => {
    render([
      msg({
        id: "sc",
        type: "scouring_suggestion",
        content: "You have a free hour.",
        payload: { gap_start: "2026-12-01T13:00:00Z", gap_end: "2026-12-01T14:00:00Z", option_tasks: {} },
        options: [
          { id: "1", label: "Deep work", source_refs: [] },
          { id: "2", label: "Rest", source_refs: [] },
        ],
      }),
    ]);
    const pills = screen.getAllByRole("button", { name: /^Reply:/ });
    expect(pills.map((p) => p.textContent)).toEqual(["Deep work", "Rest"]);
  });

  it("degrades a task_confirmation with no options to a plain bubble", () => {
    render([msg({ id: "tc", type: "task_confirmation", content: "Created a task.", options: [] })]);
    expect(screen.getByText("Created a task.")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /^Reply:/ })).not.toBeInTheDocument();
  });

  it("shows a resolved interrupt's recorded answer as a user bubble and no pills", () => {
    render([
      msg({
        id: "done",
        type: "interrupt",
        content: "Which first?",
        options: [{ id: "1", label: "The deck", source_refs: [] }],
        resolved_at: "2026-12-01T09:05:00Z",
        resolved_option_id: "1",
      }),
    ]);
    expect(screen.getByLabelText(/^You, 9:05\sAM: The deck$/)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /^Reply:/ })).not.toBeInTheDocument();
  });
});

describe("MessageList — answering", () => {
  it("posts the chosen option id when a direction pill is tapped", async () => {
    serveChat({ messages: [] });
    render([
      msg({
        id: "iq",
        type: "task_confirmation",
        content: "Confirm?",
        options: [{ id: "yes", label: "Yes", source_refs: [] }],
      }),
    ]);
    fireEvent.click(screen.getByRole("button", { name: "Reply: Yes" }));
    await waitFor(() => expect(sentBodies("POST /feed/iq/response").at(-1)).toEqual({ option_id: "yes" }));
  });
});

describe("MessageList — write confirmations", () => {
  const options = (...labels: [string, string][]) => labels.map(([id, label]) => ({ id, label, source_refs: [] }));

  it("shows the recorded answer and no buttons once answered", () => {
    render([
      msg({
        id: "c",
        type: "task_confirmation",
        content: "Create task “Gym”?",
        options: options(["y", "Yes"], ["n", "No"]),
        resolved_at: "2026-12-01T09:05:00Z",
        resolved_option_id: "y",
      }),
    ]);
    expect(screen.getByLabelText(/^You, 9:05\sAM: Yes$/)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /^Reply:/ })).not.toBeInTheDocument();
  });

  it("lets several items be ticked and sent, with no text box", async () => {
    serveChat({ messages: [] });
    render([
      msg({
        id: "d",
        type: "task_confirmation",
        content: "Which tasks should I delete?",
        payload: { multiselect: true },
        options: options(["1", "Gym shoes"], ["2", "Gym fees"], ["0", "Keep them all"]),
      }),
    ]);
    expect(screen.queryByRole("textbox")).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Reply: Gym shoes" }));
    fireEvent.click(screen.getByRole("button", { name: "Reply: Gym fees" }));
    fireEvent.click(screen.getByRole("button", { name: "Send" }));
    await waitFor(() => expect(sentBodies("POST /feed/d/response").at(-1)).toEqual({ option_ids: ["1", "2"] }));
  });
});
