# Feature F1.2 + F1.3 — Chat feed + Real-time delivery (`/chat`)

**Combined** because F1.3 (SSE) touches the same files F1.2 creates (the feed query cache, the composer).
One agent owns all chat files. PRD §5.1 + design-system §7.1. **The home screen.**

**Branch:** `feature/phase1-frontend`. **Depends on Feature Fb** (the backend chat/SSE API) — build this
only after Fb has landed and `pnpm gen:api` has regenerated `web/openapi.json` + `schema.d.ts` with the
new endpoints (`GET/POST/PATCH /conversations`, `GET /feed?conversation_id=`, `POST /conversations/{id}/messages`,
`GET /stream`). Touches `web/src/app/(app)/chat/`, `web/src/components/chat/`, `web/src/lib/chat/`,
and reuses the existing `src/components/interrupt-card.tsx`.

**Current state:** `src/app/(app)/chat/page.tsx` is a placeholder EmptyState. `interrupt-card.tsx` +
`src/lib/interrupts/answer.ts` exist (the 1.11 standalone card) and are the pattern to host here.

---

## Layout (design-system §7.1)
Two-pane on desktop (≥768px): a **conversation list** (left, ~18rem) + the **selected conversation**
(right, 42rem max column). On mobile: the list is a screen; tapping a conversation pushes the thread;
a "new conversation" + back affordance. URL holds the selected conversation (`/chat?c=<id>`), like the
tasks/goals `?task=`/`?goal=` panel pattern. Default selection = the most recent conversation (today's
briefing conversation if present).

---

## Message-type rendering (PRD §5.1 table — every type covered)
A `<MessageList>` maps each `MessageRead` to a renderer switched on `message.type` + `message.role`:

| Type | Renderer |
|---|---|
| `text` | `<ChatBubble>` — assistant left (`--assistant-bubble`/`--ink`), user right (`--accent-soft`/`--ink`), radius 14px (4px on the speaker-corner), max 85% col, no shadow. Metadata line "MyPA · 9:02" / "9:02" in `--ink-3` below. Group consecutive same-side turns within 2 min (one metadata line). |
| `briefing` | `<BriefingCard>` — level-1 card, `--radius-lg`, 20px pad; serif `text-title` heading (the date), the `what_changed` items (each with its `source_refs` deep-links — tasks/goals/events — per 1.10.11), then the 2–3 direction **option pills**, then any nested clarifying question. Renders `source_refs` as links into /tasks /goals. |
| `interrupt` | assistant bubble + **option pills row** beneath it — host the existing `interrupt-card.tsx` logic inline (single=radio/≤3, multi=checkbox/≤9, always a free-text box). |
| `task_confirmation` | assistant bubble + pills (Yes / Edit / Dismiss) — the interrupt pattern specialized. (If the backend emits no such rows yet, the renderer still exists; it degrades to a plain bubble when `options` is empty.) |
| `scouring_suggestion` | assistant bubble + **up to 4 pills** (deep-focus `Brain`, light-focus `Feather`, passive `Headphones`, rest `Coffee` — Rest **always last**), wrapping on narrow widths. |
| system (e.g. "Gmail disconnected") | centered `text-xs` `--ink-2` line with a `--warning` icon + Settings link (design-system §7.1, PRD §7). |

### Option pills (shared `<OptionPills>`, design-system §7.1)
- Outlined pills (`--surface`, 1px `--border-strong`, `text-sm` 500, full radius), 36px / **44px touch**,
  gap 8px, **wrap never scroll**. Hover `--muted`, press `scale(0.97)`, 2px `--accent` focus ring.
- Single-select: clicking a pill (a) POSTs the answer (`POST /feed/{id}/response` via the existing
  `useAnswerInterrupt`, extended for the feed cache), (b) the chosen pill becomes the user's outgoing
  bubble, (c) the pill row retires (fade 150ms → height collapse, §6.2). **No lingering selected state.**
- Composer stays enabled while pills show — a typed reply is a valid answer.
- **Resolved messages reload as plain history** (backend is source of truth: `resolved_at != null` →
  never re-render pills; show the recorded answer as a user bubble). `role="group"` labelled by the
  question; each pill `aria-label="Reply: <label>"`.

---

## Data layer (`src/lib/chat/`)
- `queryKeys.conversations.list()`, `queryKeys.feed.conversation(id)` (add to the `queryKeys` factory).
- `useConversations()` — `useInfiniteQuery` over `GET /conversations` (last-activity order).
- `useConversationMessages(id)` — `useInfiniteQuery` over `GET /feed?conversation_id=&before=`, **paginated
  upward** (older pages), newest at bottom; a 3-shape skeleton while loading (§7.1). `STALE_TIME.chatHistory`
  is already `Infinity` (kept fresh by the stream).
- `useSendMessage(conversationId)` — `useMutation` POST `/conversations/{id}/messages`; **optimistic**:
  immediately append the user bubble to the feed cache (70% opacity until confirmed, §7.6); on error keep
  the text in the composer + mark the bubble "Not sent · Retry"; the assistant reply arrives via SSE, not
  the POST response (PRD §5.1.4). `networkMode` matches the tasks "last-action" opt-out.
- `useCreateConversation()`, `useRenameConversation()` — POST/PATCH `/conversations`.
- `useAnswerFeedMessage()` — generalize `src/lib/interrupts/answer.ts` to also **patch the feed cache**
  (mark the message resolved + append the user bubble) now that a feed query exists; the interrupt card's
  `shortcut:` comment ("invalidation lands with the SSE feed in F1.3") is cashed here.

## Real-time (F1.3) — `src/lib/chat/stream.ts`
- `useChatStream()` mounted once on `/chat`: opens **one** `EventSource` to `/api/v1/stream?token=<access>`
  (the in-memory token appended as a query param — EventSource can't set headers; Fb documents this).
  Each event is a `MessageRead` carrying `conversation_id`; **append to that conversation's feed cache**
  (TanStack `setQueryData`), so other conversations update too. Dedupe by `seq`. New **live** assistant
  messages animate (fade + rise 6px, 240ms — history does not, §6.2). Bump the conversation's list recency.
- **Reconnect:** rely on EventSource's native reconnect; show the "Reconnecting…" banner (design-system
  §7.6 / §6.2) only after **3 s** of a dropped connection; clear silently on reconnect. Track
  `last_event_id` (= last `seq` seen) so the browser replays with it (Fb flushes `seq>last` from the DB).
- **Token refresh:** if the stream 401s (token expired), refresh via the existing single-flight path and
  reopen with the fresh token.

## Composer (`<Composer>`, design-system §7.1)
Fixed bottom, `--surface` level-1 `--radius-lg`, auto-growing textarea (1–6 lines then scroll, **16px**),
`ArrowUp` send icon-button (`--accent`, 36px, `aria-label="Send"`, disabled while empty). **Enter sends,
Shift+Enter newlines.** Failed send keeps text + "Not sent · Retry". No attachments (Phase 1).

## Scroll (design-system §7.1)
Stick to bottom on new messages only when within 120px of the bottom; otherwise a "New message ↓" pill
above the composer. History paginates/virtualizes upward (PRD §8 — at minimum windowed `useInfiniteQuery`
with a top sentinel; full virtualization optional, note as `shortcut:` if windowing suffices at Phase-1
volume). The feed is `role="log" aria-live="polite"`; each message has an accessible name (§9).

## Conversation list
Rows ordered by `last_activity_at`: title (daily = date, user-started = auto-title), last-activity time.
"+ New conversation" starts a `user_started` thread (auto-titled from the first message, renameable via an
inline rename / the panel). Active row highlighted (`--sunken`).

---

## Slices (each: build → colocated MSW test → `pnpm lint/typecheck/test`)
1. **Feed data layer + `<ChatBubble>` + `<MessageList>` type switch** (text/briefing/interrupt rendered;
   others stubbed to plain bubble) against `GET /feed?conversation_id=`. Host the interrupt-card logic.
2. **Conversation list + selection + URL state + `useConversations`/create/rename**; two-pane desktop /
   stacked mobile.
3. **Composer + `useSendMessage`** (optimistic user bubble, Not-sent/Retry, Enter/Shift+Enter).
4. **`<BriefingCard>` + `<ScouringPills>` + `task_confirmation` + `<OptionPills>`** (all 5 types fully
   rendered, resolved-state handling, source-ref deep links).
5. **F1.3 SSE** — `useChatStream`, cache append, live-message animation, "Reconnecting…" banner, token
   refresh, replay via `Last-Event-ID`.
6. **F1.8 for chat** — chat empty state ("Nothing yet.", design-system §7.6), 3-shape loading skeleton,
   the integration-disconnected system message, offline/waiting-to-send bubble at 70% opacity.

## Conventions (from the web/ map — mirror exactly)
- openapi-fetch via `api` + `unwrap`; types off `components["schemas"][...]`; hooks in `src/lib/chat/*`.
- Tailwind v4 tokens only (no raw values); `cn` from `src/lib/utils.ts`; shadcn/radix-ui unified imports;
  lucide-react icons. Reuse `EmptyState`, `Skeleton`, `offline-banner`, the `DetailPanel` pattern if a
  rename panel is wanted.
- Colocated `*.test.tsx` + MSW (`src/test/server.ts`, `renderWithProviders`); for SSE, inject a fake
  EventSource (a small test double) and assert cache appends + the reconnect banner timing.
- **Next 16 caveat:** read `node_modules/next/dist/docs/` before any Next API (`web/AGENTS.md`).
- Do **not** commit; hand back with all checks green + a note on anything deferred (`shortcut:`).

## Risk
- **SSE is the hardest piece** — connection lifecycle, dedupe by `seq`, cache routing by `conversation_id`,
  reconnect/replay, token refresh on stream 401. Build it last (slice 5) on a working polling-free feed so
  it's isolated and testable with a fake EventSource.
- **Optimistic send vs SSE echo:** the user's own message is both optimistically rendered AND echoed by the
  stream (Fb publishes the user turn too) — dedupe the optimistic bubble against the SSE `seq` so it isn't
  shown twice (reconcile on the real id).
- **Answered-interrupt reload** must trust the backend `resolved_at` and never re-show pills (PRD §5.1.2).
- Virtualization is optional at Phase-1 volume — windowed infinite query is acceptable; flag if so.
