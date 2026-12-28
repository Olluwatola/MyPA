import { act, fireEvent, screen, waitFor } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { appendMessageToFeed } from "@/lib/chat/queries";
import { makeMessage, serveChat, sentBodies } from "@/test/chat-server";
import { renderWithProviders } from "@/test/render";
import { ChatFeed } from "./chat-feed";
import { stubVirtualViewport } from "./virtual-test-env";

stubVirtualViewport();

const CONV = "c1";

function renderFeed() {
  return renderWithProviders(<ChatFeed conversationId={CONV} liveIds={new Set()} />);
}

/** The feed's scroll viewport (the `overflow-y-auto` element ChatFeed owns). */
function scrollEl(container: HTMLElement): HTMLElement {
  return container.querySelector(".overflow-y-auto") as HTMLElement;
}

describe("ChatFeed — virtualized list", () => {
  it("renders the loaded messages and keeps same-side grouping (one metadata line per group)", async () => {
    serveChat({
      messages: [
        makeMessage({ seq: 1, conversation_id: CONV, role: "assistant", content: "First reply", created_at: "2026-12-01T09:02:00Z" }),
        makeMessage({ seq: 2, conversation_id: CONV, role: "assistant", content: "Second reply", created_at: "2026-12-01T09:03:00Z" }),
      ],
    });
    renderFeed();

    expect(await screen.findByText("First reply")).toBeInTheDocument();
    expect(screen.getByText("Second reply")).toBeInTheDocument();
    // Grouped (same side, within 2 min): the metadata line shows once, not once per bubble.
    expect(screen.getAllByText(/MyPA ·/)).toHaveLength(1);
  });

  it("shows the empty state when the conversation has no messages", async () => {
    serveChat({ messages: [] });
    renderFeed();
    expect(await screen.findByText("Nothing yet.")).toBeInTheDocument();
  });

  it("fetches the older page when scrolled to the top", async () => {
    // A full first page (limit 40) makes the feed report another page is available.
    const messages = Array.from({ length: 41 }, (_, i) =>
      makeMessage({ seq: i + 1, conversation_id: CONV, content: `Message ${i + 1}` }),
    );
    serveChat({ messages });
    const { container } = renderFeed();
    // The newest full page loads first (seqs 2..41); "Message 2" is the oldest row in view.
    await screen.findByText("Message 2");

    const el = scrollEl(container);
    el.scrollTop = 0;
    fireEvent.scroll(el);

    // Near the top with another page available → the older page is fetched (`before=<seq>`).
    await waitFor(() => expect(sentBodies("GET /feed").length).toBeGreaterThanOrEqual(2));
    expect(sentBodies("GET /feed").some((q) => typeof q === "string" && q.includes("before="))).toBe(true);
  });

  it("offers the 'New message' pill for an incoming message while scrolled up, and clears it on jump", async () => {
    serveChat({
      messages: [makeMessage({ seq: 1, conversation_id: CONV, role: "assistant", content: "Earlier" })],
    });
    const { container, queryClient } = renderFeed();
    await screen.findByText("Earlier");

    // Force "not near the bottom": a tall scroll range parked at the top.
    const el = scrollEl(container);
    Object.defineProperty(el, "scrollHeight", { configurable: true, value: 4000 });
    el.scrollTop = 0;
    fireEvent.scroll(el);

    act(() => {
      appendMessageToFeed(queryClient, makeMessage({ seq: 99, conversation_id: CONV, role: "assistant", content: "Fresh briefing" }));
    });

    // By text: a lookup by role can outlast its one-second limit on a loaded machine (issue 29).
    const pill = await screen.findByText("New message");
    fireEvent.click(pill);
    await waitFor(() => expect(screen.queryByText("New message")).not.toBeInTheDocument());
  });
});
