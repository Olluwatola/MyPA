import { http, HttpResponse } from "msw";

import type { components } from "@/lib/api/schema";
import { API, server } from "./server";

type Conversation = components["schemas"]["ConversationRead"];
type Message = components["schemas"]["MessageRead"];

/** An in-memory stand-in for the chat routes (Feature Fb), newest-activity first. */
export const chatDb = {
  conversations: [] as Conversation[],
  messages: [] as Message[],
  /** Request bodies/queries the app sent, by "METHOD /path". */
  bodies: new Map<string, unknown[]>(),
};

export function sentBodies(key: string): unknown[] {
  return chatDb.bodies.get(key) ?? [];
}

function record(key: string, value: unknown) {
  chatDb.bodies.set(key, [...(chatDb.bodies.get(key) ?? []), value]);
}

let counter = 0;
const uuid = () => `00000000-0000-7000-8000-${String((counter += 1)).padStart(12, "0")}`;

export function makeConversation(overrides: Partial<Conversation> = {}): Conversation {
  return {
    id: uuid(),
    kind: "user_started",
    title: `Conversation ${counter}`,
    user_id: "0199a0c0-0000-7000-8000-000000000001",
    last_activity_at: new Date(Date.now() - 3_600_000).toISOString(),
    ...overrides,
  };
}

export function makeMessage(overrides: Partial<Message> = {}): Message {
  counter += 1;
  return {
    id: uuid(),
    seq: counter,
    conversation_id: "c1",
    role: "assistant",
    type: "text",
    channel: "in_app",
    content: `Message ${counter}`,
    created_at: new Date(Date.now() - 3_600_000 + counter * 1000).toISOString(),
    ...overrides,
  };
}

/** Registers the conversation/feed/message/response routes against the two in-memory arrays. */
export function serveChat(
  { conversations = [], messages = [] }: { conversations?: Conversation[]; messages?: Message[] } = {},
) {
  chatDb.conversations = conversations;
  chatDb.messages = messages;
  let seq = Math.max(0, ...messages.map((m) => m.seq));

  server.use(
    // The feed's system-notice reads integration health; everything connected by default.
    http.get(`${API}/integrations/status`, () =>
      HttpResponse.json({
        email: { connected: true, account: "ada@example.com", connected_at: null },
        calendar: { connected: true, account: "ada@example.com", connected_at: null },
        telegram: { linked: true, health: null },
        notion: { connected: true, workspace_name: "Ada", shared_page_count: 1, connected_at: null },
      }),
    ),
    http.get(`${API}/conversations`, ({ request }) => {
      const url = new URL(request.url);
      record("GET /conversations", url.search);
      const page = Number(url.searchParams.get("page") ?? 1);
      const perPage = Number(url.searchParams.get("items_per_page") ?? 30);
      const ordered = [...chatDb.conversations].sort((a, b) => b.last_activity_at.localeCompare(a.last_activity_at));
      return HttpResponse.json({
        data: ordered.slice((page - 1) * perPage, page * perPage),
        total_count: ordered.length,
        has_more: page * perPage < ordered.length,
        page,
        items_per_page: perPage,
      });
    }),
    http.post(`${API}/conversations`, async ({ request }) => {
      const body = (await request.json()) as { title?: string | null };
      record("POST /conversations", body);
      const conversation = makeConversation({
        title: body.title ?? "New conversation",
        last_activity_at: new Date().toISOString(),
      });
      chatDb.conversations = [conversation, ...chatDb.conversations];
      return HttpResponse.json(conversation, { status: 201 });
    }),
    http.patch(`${API}/conversations/:id`, async ({ params, request }) => {
      const body = (await request.json()) as { title?: string };
      record(`PATCH /conversations/${params.id}`, body);
      const conversation = chatDb.conversations.find((c) => c.id === params.id);
      if (!conversation) return HttpResponse.json({ detail: "Not found." }, { status: 404 });
      Object.assign(conversation, body);
      return HttpResponse.json(conversation);
    }),
    http.post(`${API}/conversations/:id/messages`, async ({ params, request }) => {
      const body = (await request.json()) as { content: string };
      record(`POST /conversations/${params.id}/messages`, body);
      const message = makeMessage({
        conversation_id: params.id as string,
        role: "user",
        type: "text",
        content: body.content,
        seq: (seq += 1),
        created_at: new Date().toISOString(),
      });
      chatDb.messages.push(message);
      return HttpResponse.json(message, { status: 201 });
    }),
    http.get(`${API}/feed`, ({ request }) => {
      const url = new URL(request.url);
      record("GET /feed", url.search);
      const conversationId = url.searchParams.get("conversation_id");
      const before = url.searchParams.get("before");
      const limit = Number(url.searchParams.get("limit") ?? 40);
      const all = chatDb.messages
        .filter((m) => !conversationId || m.conversation_id === conversationId)
        .filter((m) => before == null || m.seq < Number(before))
        .sort((a, b) => b.seq - a.seq); // newest first
      const dataPage = all.slice(0, limit);
      return HttpResponse.json({
        data: dataPage,
        next_before: dataPage.length === limit ? dataPage[dataPage.length - 1].seq : null,
      });
    }),
    http.post(`${API}/feed/:messageId/response`, async ({ params, request }) => {
      const body = (await request.json()) as {
        option_id?: string;
        option_ids?: string[];
        text?: string;
      };
      record(`POST /feed/${params.messageId}/response`, body);
      const message = chatDb.messages.find((m) => m.id === params.messageId);
      if (!message) return HttpResponse.json({ detail: "Not found." }, { status: 404 });
      const already = message.resolved_at != null;
      if (!already) {
        message.resolved_at = new Date().toISOString();
        message.resolved_option_id = body.option_id ?? null;
        message.resolved_option_ids = body.option_ids ?? null;
        message.resolved_text = body.text ?? null;
      }
      return HttpResponse.json({ accepted: !already, message });
    }),
  );
}
