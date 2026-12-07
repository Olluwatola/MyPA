"use client";

import { useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";

import { apiOrigin } from "@/lib/api/url";
import { refreshAccessToken } from "@/lib/auth/refresh";
import { getAccessToken } from "@/lib/auth/session";
import { appendMessageToFeed, bumpConversation, type Message } from "./queries";

/** The "Reconnecting…" banner shows only after this long down, so a blip doesn't flash it (§6.2). */
export const RECONNECT_BANNER_DELAY_MS = 3000;
const CLOSED = 2; // EventSource.CLOSED

export type StreamEvent = { data: string; lastEventId?: string };
/** An ephemeral action-trace step (backend `encode_agent_step`): never persisted, never replayed. */
export type AgentStep = { kind: "agent_step"; conversation_id: string; step: number; text: string };
export interface EventSourceLike {
  close(): void;
  readyState: number;
  onopen: (() => void) | null;
  onmessage: ((event: StreamEvent) => void) | null;
  onerror: (() => void) | null;
  addEventListener?: (type: string, listener: (event: StreamEvent) => void) => void;
}
export type EventSourceFactory = (url: string) => EventSourceLike;

function defaultFactory(url: string): EventSourceLike | null {
  if (typeof EventSource === "undefined") return null;
  return new EventSource(url, { withCredentials: true }) as unknown as EventSourceLike;
}

/**
 * The single live connection for `/chat` (F1.3). One `EventSource` carries every conversation's
 * messages; each is routed into its feed cache by `conversation_id` and deduped by `seq`. The native
 * layer auto-reconnects and replays from `Last-Event-ID`; we additionally refresh the access token
 * and reopen ourselves when the stream closes (a 401 the browser can't see otherwise). Returns the
 * "Reconnecting…" flag and the ids of messages that arrived live (so they animate in).
 */
export function useChatStream({
  enabled,
  eventSourceFactory = defaultFactory,
}: {
  enabled: boolean;
  eventSourceFactory?: EventSourceFactory | ((url: string) => EventSourceLike | null);
}) {
  const queryClient = useQueryClient();
  const [reconnecting, setReconnecting] = useState(false);
  const [liveIds, setLiveIds] = useState<Set<string>>(() => new Set());
  // Live action-trace lines per conversation (the "thinking" steps), appended as agent_step events
  // arrive and dropped when that conversation's reply lands.
  const [thinkingSteps, setThinkingSteps] = useState<Map<string, string[]>>(() => new Map());
  const lastEventId = useRef<string | null>(null);

  useEffect(() => {
    if (!enabled) return;
    let source: EventSourceLike | null = null;
    let bannerTimer: ReturnType<typeof setTimeout> | null = null;
    let stopped = false;

    const armBanner = () => {
      if (!bannerTimer) bannerTimer = setTimeout(() => setReconnecting(true), RECONNECT_BANNER_DELAY_MS);
    };
    const clearBanner = () => {
      if (bannerTimer) clearTimeout(bannerTimer);
      bannerTimer = null;
    };

    const open = (token: string) => {
      const params = new URLSearchParams({ token });
      if (lastEventId.current) params.set("last_event_id", lastEventId.current);
      source = eventSourceFactory(`${apiOrigin()}/api/v1/stream?${params.toString()}`);
      if (!source) return;

      source.onopen = () => {
        clearBanner();
        setReconnecting(false);
      };
      source.onmessage = (event) => {
        const message = JSON.parse(event.data) as Message;
        lastEventId.current = event.lastEventId || String(message.seq);
        appendMessageToFeed(queryClient, message);
        bumpConversation(queryClient, message.conversation_id, message.created_at);
        if (message.role === "assistant") {
          setLiveIds((previous) => new Set(previous).add(message.id));
        }
        // The reply (or any non-user turn) for this conversation landed — clear its thinking trace.
        if (message.role !== "user") {
          setThinkingSteps((previous) => {
            if (!previous.has(message.conversation_id)) return previous;
            const next = new Map(previous);
            next.delete(message.conversation_id);
            return next;
          });
        }
      };
      // Ephemeral action-trace steps arrive as a named event (no Last-Event-ID), not via onmessage.
      source.addEventListener?.("agent_step", (event) => {
        const { conversation_id, text } = JSON.parse(event.data) as AgentStep;
        setThinkingSteps((previous) => {
          const next = new Map(previous);
          next.set(conversation_id, [...(previous.get(conversation_id) ?? []), text]);
          return next;
        });
      });
      source.onerror = () => {
        armBanner();
        // Closed for good (e.g. an expired token's 401): refresh and reopen with a fresh token.
        if (source?.readyState === CLOSED) {
          source.close();
          void reopenWithFreshToken();
        }
      };
    };

    const reopenWithFreshToken = async () => {
      const result = await refreshAccessToken();
      if (stopped) return;
      if (result.kind === "token") open(result.token);
      // offline / signedOut: leave the banner up; the route guard handles a real sign-out.
    };

    const token = getAccessToken();
    if (token) open(token);
    else void reopenWithFreshToken();

    return () => {
      stopped = true;
      clearBanner();
      source?.close();
    };
  }, [enabled, eventSourceFactory, queryClient]);

  return { reconnecting, liveIds, thinkingSteps };
}
