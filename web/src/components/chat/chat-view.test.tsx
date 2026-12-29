import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { describe, expect, it } from "vitest";

import { makeConversation, makeMessage, sentBodies, serveChat } from "@/test/chat-server";
import { navigation } from "@/test/navigation-mock";
import { renderWithProviders } from "@/test/render";
import { API, server } from "@/test/server";
import { ChatView } from "./chat-view";
import { stubVirtualViewport } from "./virtual-test-env";

stubVirtualViewport();

function render(search = "") {
  navigation.pathname = "/chat";
  navigation.search = search;
  return renderWithProviders(<ChatView />);
}

const newer = new Date(Date.now() - 1000).toISOString();
const older = new Date(Date.now() - 3_600_000).toISOString();

describe("ChatView", () => {
  it("shows the conversation list and auto-opens the most recent thread on desktop", async () => {
    serveChat({
      conversations: [
        makeConversation({ id: "c-old", title: "Old chat", last_activity_at: older }),
        makeConversation({ id: "c-new", title: "Recent chat", last_activity_at: newer }),
      ],
      messages: [makeMessage({ seq: 1, conversation_id: "c-new", content: "Latest briefing" })],
    });
    render();

    expect(await screen.findByText("Recent chat")).toBeInTheDocument();
    expect(screen.getByText("Old chat")).toBeInTheDocument();
    expect(await screen.findByText("Latest briefing")).toBeInTheDocument();
  });

  it("opens the thread named in the URL and switches when another row is picked", async () => {
    serveChat({
      conversations: [
        makeConversation({ id: "c-old", title: "Old chat", last_activity_at: older }),
        makeConversation({ id: "c-new", title: "Recent chat", last_activity_at: newer }),
      ],
      messages: [
        makeMessage({ seq: 1, conversation_id: "c-new", content: "In recent" }),
        makeMessage({ seq: 2, conversation_id: "c-old", content: "In old" }),
      ],
    });
    render("c=c-old");
    expect(await screen.findByText("In old")).toBeInTheDocument();

    await userEvent.click(screen.getByRole("button", { name: /^Recent chat/ }));
    await waitFor(() => expect(navigation.search).toContain("c=c-new"));
    expect(await screen.findByText("In recent")).toBeInTheDocument();
  });

  it("sends a message optimistically and posts it", async () => {
    serveChat({
      conversations: [makeConversation({ id: "c1", title: "Chat", last_activity_at: newer })],
      messages: [makeMessage({ seq: 1, conversation_id: "c1", content: "Hi" })],
    });
    render();
    await screen.findByText("Hi");

    await userEvent.type(screen.getByLabelText("Message MyPA"), "Move the deadline");
    await userEvent.click(screen.getByRole("button", { name: "Send" }));

    // The optimistic user bubble shows immediately.
    expect(await screen.findByText("Move the deadline")).toBeInTheDocument();
    await waitFor(() =>
      expect(sentBodies("POST /conversations/c1/messages").at(-1)).toEqual({ content: "Move the deadline" }),
    );
  });

  it("starts a new conversation", async () => {
    serveChat({ conversations: [makeConversation({ id: "c1", title: "Chat", last_activity_at: newer })] });
    render();
    await screen.findByText("Chat");

    await userEvent.click(screen.getByRole("button", { name: /New conversation/ }));
    await waitFor(() => expect(sentBodies("POST /conversations")).toHaveLength(1));
  });

  it("renames the active conversation", async () => {
    serveChat({ conversations: [makeConversation({ id: "c1", title: "Chat", last_activity_at: newer })] });
    render();
    await screen.findByText("Chat");

    await userEvent.click(screen.getByRole("button", { name: "Rename conversation" }));
    const input = screen.getByLabelText("Conversation title");
    await userEvent.clear(input);
    await userEvent.type(input, "Project Atlas{Enter}");
    await waitFor(() => expect(sentBodies("PATCH /conversations/c1").at(-1)).toEqual({ title: "Project Atlas" }));
  });

  it("shows the empty state when there are no conversations", async () => {
    serveChat({ conversations: [] });
    render();
    expect(await screen.findByText("Nothing yet.")).toBeInTheDocument();
  });

  it("warns in the feed when Gmail has disconnected", async () => {
    serveChat({
      conversations: [makeConversation({ id: "c1", title: "Chat", last_activity_at: newer })],
      messages: [makeMessage({ seq: 1, conversation_id: "c1", content: "Hi" })],
    });
    server.use(
      http.get(`${API}/integrations/status`, () =>
        HttpResponse.json({
          email: { connected: true, account: null, connected_at: null, needs_reconnect: true },
          calendar: { connected: true, account: null, connected_at: null, needs_reconnect: false },
          telegram: { connected: false },
          notion: { connected: false, workspace_name: null, shared_page_count: 0, needs_reconnect: false },
        }),
      ),
    );
    render();
    expect(await screen.findByText(/Gmail disconnected/)).toBeInTheDocument();
  });

  it("deletes a conversation only after the confirm box, and leaves it when the open one goes", async () => {
    const deleted: string[] = [];
    serveChat({
      conversations: [makeConversation({ id: "c-new", title: "Recent chat", last_activity_at: newer })],
      messages: [makeMessage({ seq: 1, conversation_id: "c-new", content: "In recent" })],
    });
    server.use(
      http.delete(`${API}/conversations/:id`, ({ params }) => {
        deleted.push(String(params.id));
        return new HttpResponse(null, { status: 204 });
      }),
    );
    render("c=c-new");
    const trash = await screen.findByRole("button", { name: "Delete conversation: Recent chat" });

    await userEvent.click(trash);
    await userEvent.click(await screen.findByRole("button", { name: "Cancel" }));
    expect(deleted).toEqual([]);
    await waitFor(() => expect(trash).toHaveFocus());

    await userEvent.click(trash);
    await userEvent.click(await screen.findByRole("button", { name: "Delete conversation" }));
    await waitFor(() => expect(screen.queryByText("Recent chat")).not.toBeInTheDocument());
    expect(deleted).toEqual(["c-new"]);
  });
});
