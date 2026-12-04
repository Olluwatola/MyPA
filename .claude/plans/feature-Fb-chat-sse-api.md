# Feature Fb — In-app Chat & SSE backend (the deferred 1.10.5 seams)

**Why this exists:** 1.10.5 shipped the conversation/message model but **deferred the in-app REST
surface and the SSE stream to the F1.2/F1.3 track** (see `feed.py` docstring: "No POST-a-message
route and no SSE stream yet"). The frontend chat feed cannot exist without these. This is the
**critical path** — F1.2 and F1.3 both block on it. Backend-only; no `web/` work except the openapi
regen at the end.

**Branch:** `feature/phase1-frontend` (shared with the whole frontend push). Backend files only.

**What exists already (reuse, do not rebuild):**
- `GET /feed` (flat cursor page over `message`, ordered by `seq`) + `POST /feed/{id}/response`
  (`api/v1/feed.py`). `seq` is a per-user monotonic identity — the SSE event id.
- `Conversation` model + `crud_conversations` (FastCRUD) + `ConversationRead/CreateInternal/Update`
  (`models/conversation.py`, `schemas/conversation.py`). `kind` = daily_briefing|user_started|clarification,
  `title`, `last_activity_at` (recency key, indexed), `summary`/watermarks.
- `generate_chat_reply(db, user_id, conversation_id)` (`core/llm/chat.py`) — the agent entry; already
  called from `process_telegram_message`. Returns `AgentResult|AgentSuspended`; the Telegram job
  persists the assistant message + delivers.
- `get_or_create_todays_conversation`, `resolve_target_conversation`, `on_user_sent` (`core/chat/`).
- `crud_messages` with `get_multi_by_cursor`, `create`.
- ARQ worker (`core/worker.py`), Redis pool (`queue.pool`), `local_session()`.

---

## §1 — Calls to confirm before building

1. **SSE fan-out via Redis pub/sub** (not DB polling). A new `core/realtime/stream.py`:
   `publish_message(redis, user_id, message_dict)` → `PUBLISH mypa:stream:{user_id}` (JSON); the SSE
   endpoint `SUBSCRIBE`s. Recommend. (Alt: the frontend keeps polling `GET /feed` — rejected, PRD §5.1.4
   mandates a live stream.)
2. **One per-user stream, replay via `Last-Event-ID`** (N-48). On connect, read the header / `?last_event_id`,
   **flush DB messages with `seq > last` first** (the overlap), then switch to live pub/sub; dedupe by
   `seq` on the client. Recommend.
3. **In-app resume for agent suspensions.** Today `POST /feed/{id}/response` on an interrupt enqueues
   `resume_agent_ask` **only if the user has a Telegram link** (else it warns and drops). Fix: the
   resume path must deliver the resumed reply **to whichever channel answered** — in-app answers resume
   and publish to SSE, not Telegram. Make `chat_id` optional through `resume_agent_run`/`resume_agent_ask`
   and route delivery by the answer's `channel`. Recommend (otherwise in-app-only users can't use interrupts).
4. **Message POST triggers a background reply, returned over SSE, not in the POST response** (PRD §5.1.4).
   `POST /conversations/{id}/messages` persists the user turn, publishes it to SSE, enqueues
   `run_chat_reply`, and returns the stored user message (202-style, but 201 with the user message body).
   The assistant turn arrives via SSE. Recommend.
5. **Reuse `GET /feed` for per-conversation history by adding a `conversation_id` filter**, rather than a
   separate endpoint — `GET /feed?conversation_id=…&before=…`. Keeps one cursor/ETag path. The flat
   (no-filter) form stays for back-compat. Recommend (vs a new `/conversations/{id}/messages` GET).

---

## Endpoints to add (all under `get_current_user`, tenant-scoped)

New router `api/v1/conversations.py` (`prefix="/conversations"`, `tags=["conversations"]`):
- **`GET /conversations`** → `PaginatedListResponse[ConversationRead]`, ordered by `last_activity_at desc`,
  page/items_per_page like tasks/goals. The conversation list for the sidebar.
- **`POST /conversations`** → `ConversationRead` (201). Body `{title?: str}`; creates a `user_started`
  conversation (title defaults to a placeholder, auto-set from the first message if blank — N-54). No
  message yet.
- **`PATCH /conversations/{id}`** → `ConversationRead`. Body `{title}`; rename (N-54). Owner-checked.
- **`POST /conversations/{id}/messages`** → `MessageRead` (201). Body `{content}` (new
  `ChatMessageCreate`, `extra="forbid"`, 1–4000 chars). Validates ownership; persists a `role="user",
  type="text", channel="in_app"` message via `crud_messages`; bumps `conversation.last_activity_at`;
  auto-titles the conversation if still untitled; **publishes the user message to SSE**; **enqueues
  `run_chat_reply(user_id, conversation_id)`**; returns the stored user message. Reuses `on_user_sent`
  if it already does the activity bump / title.

Extend `api/v1/feed.py`:
- **`GET /feed`** gains optional `conversation_id: uuid | None` query → when present, filters the cursor
  page to that conversation (pass through to `crud_messages.get_multi_by_cursor`). ETag unchanged.

New router `api/v1/stream.py` (`prefix="/stream"`, `tags=["stream"]`):
- **`GET /stream`** → `text/event-stream` (`StreamingResponse`, or `sse-starlette` if already a dep; else a
  hand-rolled async generator — **check `pyproject.toml` first; prefer stdlib + the existing redis client,
  add no dep without need**). Reads `Last-Event-ID` header (or `?last_event_id`); flushes `seq >` that
  from the DB as `data:` events (event id = `seq`); then subscribes to `mypa:stream:{user_id}` and yields
  each published message. Sends periodic `: keep-alive` comments. Auth: `get_current_user` (the browser's
  `EventSource` can't set Authorization headers — **§1 sub-call:** accept the access token via a short-lived
  `?token=` query param that the frontend appends, validated the same way; document the trade-off, or use a
  cookie — pick the cookie-less `?token=` to match the in-memory-token design, over HTTPS only).

## Wiring the producers to SSE
A new `core/realtime/stream.py` with `publish_message(redis, user_id, message_row)`. Call it right after
an **in-app-visible** message is committed, at every producer:
- `run_chat_reply` (new ARQ job, `core/llm/chat_jobs.py` or fold into `core/chat/`): runs
  `generate_chat_reply`, persists the assistant message (or suspension message), publishes it.
- `_save_briefing` (`core/briefing/jobs.py`), the scouring save (`core/scouring/jobs.py`), and the
  interrupt/confirm persistence (`core/telegram/jobs.py:_persist_and_send_outcome` /
  `core/llm/chat.py`): after commit, `publish_message`. These already deliver to Telegram; SSE is the
  second adapter (PRD §6.4 "one composition path, multiple delivery adapters").
- The agent **resume** path (interrupt answered in-app) publishes the resumed reply to SSE.

Keep each producer's existing Telegram delivery intact — SSE is additive.

---

## Slices
1. **`run_chat_reply` job + `POST /conversations/{id}/messages`** — persist user turn, enqueue, run the
   agent, persist+publish the reply. Register the job on `worker.py`. Tests: a posted message creates the
   user row + enqueues; the job produces an assistant row. (Telegram parity already covers the agent.)
2. **Conversations REST** — `GET`/`POST`/`PATCH /conversations` + the `conversation_id` filter on `GET /feed`.
   Tests: list order by activity, create user_started, rename, ownership 403, scoped history.
3. **SSE stream + `publish_message`** — the `/stream` endpoint (replay-then-subscribe) + the publish calls
   at every producer. Tests: replay flushes `seq>last`; a published message reaches a subscribed client
   (fakeredis or a thin pub/sub fake); auth via token. **Live Redis smoke owed** (Docker) — logic unit-tested.
4. **In-app agent resume** — make `chat_id` optional, route resume delivery by `channel`; in-app interrupt
   answers publish the resumed reply to SSE. Tests: an in-app interrupt answer resumes without a Telegram
   link and publishes.
5. **openapi regen** — `pnpm gen:api` (or document the manual step) so `web/openapi.json` + `schema.d.ts`
   carry the new endpoints for the frontend agents. ruff/mypy/pytest green.

## Four-logging-services check (CLAUDE.md)
- **Decision log** — already written per completed agent run (1.10.7 slice 9); `run_chat_reply` runs the
  same `generate_chat_reply`, so the log is inherited. No new log.
- **Redaction / PHI-access** — N/A (single-user own-data; SSE/CRUD make no model call).
- **Budget** — the reply's LLM calls already meter through 1.14; SSE/CRUD spend nothing.

## Risk
- **SSE auth over EventSource** (no custom headers) → the `?token=` query param is the accepted trade-off;
  keep it short-lived and HTTPS-only, never log the query string.
- **Pub/sub delivery is at-most-once** — the `Last-Event-ID` replay-from-DB on (re)connect is what makes it
  reliable; the DB (message rows) stays the source of truth, pub/sub is only the live nudge.
- **Connection lifecycle** — unsubscribe + close the redis connection on client disconnect (ASGI
  disconnect) so connections don't leak; cap one stream per user is not required (browser opens one).
- Live Redis smoke owed (Docker down), same class as the rest.
