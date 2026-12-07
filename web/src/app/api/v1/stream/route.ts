// SSE proxy for the live chat stream (Feature Fb). The blanket `/api/:path*` rewrite in
// next.config.ts buffers `text/event-stream` through the dev proxy — events never flush until the
// connection closes, so the live push never lands and replies only appear on reload. A Route Handler
// that returns the upstream body streams it through unbuffered, in dev and prod alike. Array-form
// `rewrites()` are afterFiles, so this filesystem route wins for `/api/v1/stream`; every other
// `/api/*` path still falls through to the rewrite.

export const dynamic = "force-dynamic";

const backendUrl = process.env.BACKEND_URL ?? "http://localhost:8000";

export async function GET(request: Request): Promise<Response> {
  const { search } = new URL(request.url);
  // EventSource auto-reconnect resumes via the Last-Event-ID header; forward it so the backend's
  // replay-from-DB still works through this proxy. The `?token=` (and `?last_event_id=`) ride on `search`.
  const headers: Record<string, string> = { accept: "text/event-stream" };
  const lastEventId = request.headers.get("last-event-id");
  if (lastEventId) headers["last-event-id"] = lastEventId;

  // request.signal aborts when the browser disconnects, which aborts this fetch and lets the
  // backend see the disconnect and unsubscribe.
  const upstream = await fetch(`${backendUrl}/api/v1/stream${search}`, { headers, signal: request.signal });

  return new Response(upstream.body, {
    status: upstream.status,
    headers: {
      "content-type": "text/event-stream; charset=utf-8",
      "cache-control": "no-cache, no-transform",
      connection: "keep-alive",
      "x-accel-buffering": "no",
    },
  });
}
