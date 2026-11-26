# Feature 1.10.5 — Conversation model & chat backend

**Branch:** `feature/1.10.5-conversation-model` (from current tip)
**Status:** PLAN — awaiting Tola's sign-off (B-11 family)
**Migration tip at planning:** `f3c8a1d6b2e4` (feature 1.10) — confirm with `alembic heads` before writing the migration.

This plan is written to be **built and read in small slices.** Each slice is one commit, leaves the
app booting and `pytest`/`ruff`/`mypy` green, and ends with a read-pause (see §7). Tola can read each
diff — or take the keyboard and write a slice — before the next one starts.

---

## 1. Scope decisions (Tola, 2026-11-26)

Answered via interrupts before this plan:

1. **Reply engine — simple now, agent later.** 1.10.5 keeps the existing single-shot
   `generate_conversation_reply`, only made *conversation-scoped*. The tool-using agent (N-55) is its
   own later slice (1.10.7). This slice does **not** add tools/planning.
2. **Routing when nothing is active → today's dated conversation.** A message with no active/selected
   conversation (first-of-day on Telegram, brand-new user) joins the day's `daily_briefing`
   conversation — the same one the morning briefing uses. Not a fresh chat each time.
3. **Old data — drop, don't migrate.** The migration drops `conversation_message` + `feed_message`
   and creates the new tables empty. No data-copy code (throwaway local test data only).
4. **SSE — deferred.** No per-user live-updates stream in this slice; it ships with the web chat
   screen that consumes it (F1.3). Telegram doesn't need it.

**Also deferred, consistent with (4):** the **in-app chat REST endpoints** (POST a message, list
conversations, history). Nothing on the frontend calls them yet (F1.2 is not started), and the
existing **Telegram** path already exercises the whole new model end-to-end. The routing rule is
written channel-agnostic so F1.2/F1.3 plug straight in. *(Flagged — veto at review if you want the
web endpoints in now.)*

---

## 2. What this slice delivers

- One **`conversation`** entity + one unified **`message`** table replacing `conversation_message`
  and `feed_message`.
- The **routing rule**: given a user + channel (+ optional requested conversation), return the
  conversation a message belongs to; get-or-create today's dated conversation as the fallback.
- **Persistent chat** — the 7-day expiry + its cleanup cron are gone.
- **Conversation-scoped reply** — a reply reads *its* conversation's history, not all the user's
  messages; cross-conversation continuity stays the memory system's job (retrieval), unchanged.
- The **briefing** reconciled onto the new store (its row is a `message` of `type=briefing` in the
  day's conversation); picks/answering retargeted.
- **Telegram conversation navigation** (B-13): active head, `/chats`, select + paginate (20),
  `/reset`, proactive-push notification line.

**Out of scope (named, not forgotten):** the chat agent + tools (1.10.7), the per-user SSE stream +
in-app REST endpoints (F1.2/F1.3), interrupt generation (1.11), the frontend, **and any deletion of
conversations or messages** (deferred to Phase 2 as two own slices — see §3.1). Notion's
clarification-hijack on the Telegram inbound path is **ported mechanically, behaviour unchanged**
(its chat-ification is the #6→#2 fold, a later slice).

---

## 3. Data model

### 3.1 `conversation` (new)
`UUIDMixin` + `TimestampMixin`. **No `SoftDeleteMixin`** — there is no delete path in this slice, so
the columns would be unused. Deletion is deferred to Phase 2 as two own slices (decided 2026-11-26),
with this principle fixed now:

- **Delete is whole-conversation, not per-message.** The agent reads history *within one conversation*
  (conversation-scoped), so deleting a whole thread removes a complete unit — never a mid-thread gap.
- **If per-message delete is ever built, it is a tombstone** — keep the row and its position, redact
  `content` to "[message deleted]" — so the agent sees *that a message was there*, not a silent hole
  that makes the surrounding turns read as non-sequiturs. Never hard-remove a row from a live thread.
- Raw-message deletion is only half of privacy: the **extracted memory** (summaries/embeddings) is a
  separate surviving tier, so true "delete my data" is the privacy feature's job (N-34), handled with
  these slices, not a column here.

| column | type | notes |
|---|---|---|
| `user_id` | uuid FK users CASCADE, indexed | tenant scope |
| `kind` | str(20) | `daily_briefing` \| `user_started` |
| `title` | str | daily: the date; user-started: auto from first message, renameable (N-54) |
| `briefing_date` | date \| None | set for `daily_briefing` (the local day it's the home of); None for user-started |
| `last_activity_at` | datetime(tz) | bumped on every new message; the list orders by this |

- **One daily conversation per local day** is enforced the way the briefing already guards itself —
  the existing **user-row lock** in `core/briefing/jobs.py`, *not* a unique index. Same reason
  `feed_message`'s briefing index is deliberately non-unique: a westward time-zone change must not be
  blocked (see `feed_message.py` comment). The get-or-create helper runs under that lock.
- Explicit `DateTime(timezone=True)` on `last_activity_at` (D-05 — bare `Mapped[datetime]` is naive
  and rejected).
- **Indexes:** PK on `id`; `(user_id, last_activity_at)` — the conversation list ordered by recency
  (Telegram `/chats`, future web list) and the tenant-scope index (NFR §8, also serves plain
  `user_id` scans as the leftmost prefix); partial `(user_id, briefing_date) WHERE kind =
  'daily_briefing'` — the get-or-create-today lookup (non-unique; the row-lock is the one-per-day
  guard). No standalone `user_id` index (the composite covers it).
  - *Why `last_activity_at` in the index despite updating each message:* it's the `ORDER BY` key for
    the recency-sorted list, so the index does the ordering with no sort step. Updating it defeats
    HOT (it's an indexed column), so each message churns one index entry — incremental, O(log n),
    reclaimed by autovacuum; never a rebuild. Standard "sorted-by-recent list" trade: a trivial write
    cost for a cheap common read.

### 3.2 `message` (new — merge of `feed_message` + `conversation_message`)
`UUIDMixin` + `TimestampMixin`. Carries forward every `feed_message` field; adds `conversation_id`;
folds in `conversation_message`'s `role`/`channel`/`content`.

| column | type | notes |
|---|---|---|
| `seq` | BigInteger `Identity(always=True)`, unique, `init=False` | **unchanged from `feed_message`** — global monotonic cursor; the future SSE event id |
| `user_id` | uuid FK users CASCADE | tenant scope |
| `conversation_id` | uuid FK conversation CASCADE, indexed | **the core addition** |
| `role` | str(10) | `user` \| `assistant` |
| `type` | str(30), default `text` | `text` \| `briefing` \| `interrupt` \| `task_confirmation` \| `scouring_suggestion` |
| `channel` | str(20) | `in_app` \| `telegram` (origin of the row) |
| `content` | Text | plain text / accessible fallback |
| `payload` | JSONB(none_as_null) \| None | as `feed_message` |
| `options` | JSONB(none_as_null) \| None | as `feed_message` |
| `reply_to_id` | uuid self-FK SET NULL \| None | as `feed_message` |
| `resolved_at/_option_id/_text/_channel` | as `feed_message` | answering state |

- **`briefing_date` is dropped from the message** — it now lives on the conversation. "Today's
  briefing message" = the `type=briefing` row in today's daily conversation. Removes a column + its
  partial index. *(Flagged — small call; say if you'd rather keep it on the message.)*
- Indexes: `(conversation_id, seq)` (per-conversation ordering + paging), `(user_id, seq)` (future
  per-user SSE), `(reply_to_id)`. Ordering within a conversation is by `seq`.

### 3.3 `telegram_link` (+2 columns, B-13)
| column | type | notes |
|---|---|---|
| `active_conversation_id` | uuid FK conversation SET NULL \| None | the head the user is viewing; transient (reset clears it) |
| `last_messaged_conversation_id` | uuid FK conversation SET NULL \| None | the conversation they last *sent* to; `/reset` returns here |

**No index on the two new columns** — `telegram_link` is 1:1 per user (a single row), so the
`ON DELETE SET NULL` reverse-lookups are trivial and indexing would be over-engineering (and
conversation delete doesn't exist until Phase 2). Existing `telegram_link` indexes (`user_id` unique,
`telegram_chat_id` unique) are unchanged.

---

## 4. The routing rule (the one piece of real logic)

**Not a formal state machine** (no FSM library / transition-table abstraction — that's ceremony for
three ordered checks). Instead, the anti-muddle discipline is a hard split: **one pure function that
only reads and returns**, and **a small, fixed set of named places that may write the head.** Nothing
else touches the head. All of it lives in `core/chat/routing.py` (new), channel-agnostic so F1.2 reuses it.

### 4.1 The resolver (reads only — writes nothing)
```
resolve_target_conversation(db, user, channel, requested_conversation_id=None) -> Conversation
```
It returns the target conversation and performs no head mutation and no message write. The decision is
a single priority chain:

- **in_app + requested id** → that conversation (ownership-checked). *(no caller this slice; for F1.2)*
- **telegram** → `active_conversation_id` ?? `last_messaged_conversation_id` ?? **today's conversation**.

The **terminal** of the chain (and the answer to "nothing exists yet, not even a briefing") is one
shared helper — so it can never be forgotten:

```
get_or_create_todays_conversation(db, user, now_utc) -> Conversation
```
Newest `daily_briefing` conversation with `briefing_date == local today`, else create one; run under
the **existing briefing user-row lock** (one per local day, no unique index — §3.1). Called by the
resolver **and** the briefing job, so both land in the same row.

### 4.2 The head transitions (the only writers of the Telegram head)
`active_conversation_id` = where the user is *looking* (transient); `last_messaged_conversation_id` =
the conversation they last *sent* to (the durable home `/reset` returns to). Exactly these events move
them, each a small named function at one call site:

| Event | Effect on the head |
|---|---|
| user **sends** a message | `last_messaged = target` (that conversation becomes the home); bump `conversation.last_activity_at` |
| user **selects** a conversation via `/chats` | `active = selected` (transient — just viewing) |
| user runs **`/reset`** | clear `active` → resolver falls back to `last_messaged` |

Browsing without sending is therefore discarded by `/reset` (decision 2026-11-19); sending is what
makes a conversation "active". If a later feature (1.11 interrupts, proactive push) needs to move the
head, it adds **one row** here — it does not write the head inline elsewhere.

### 4.3 Test (the core deliverable's test)
Unit tests for the resolver — every branch of the chain, **including "nothing exists → creates
Today"** and get-or-create idempotency (two calls → one row) — plus each of the three transitions.
The resolver being pure makes these assert-on-return with no side-effect setup.

---

## 5. Build slices (one commit each, read-pause between)

New tables are added **alongside** the old ones first; callers migrate one slice at a time; the old
tables are dropped **last**. That way every slice compiles and its tests pass.

### Slice 1 — New tables, CRUD, routing rule *(foundation)*
- Models: `conversation`, `message`. Schemas (Base/Create/Read/Update per convention). CRUD:
  `crud_conversations`, `crud_messages`. `telegram_link` + 2 columns.
- **Migration** (`alembic revision`, tip `f3c8a1d6b2e4`): CREATE the two tables, ADD the two
  telegram columns. **Does not drop the old tables yet.**
- `core/chat/routing.py` + `get_or_create_todays_conversation`.
- Register the new models in `models/__init__.py`.
- **Test:** routing-rule unit tests (each branch + get-or-create idempotency). Migration round-trip
  on real Postgres, `\d` hand-check, live create/read smoke on both tables.
- App behaviour unchanged; still boots.

### Slice 2 — Chat/Telegram path onto `message`
- `generate_conversation_reply(db, user_id, conversation_id)` — reads the last N `message` rows of
  **that conversation** (not all the user's). Memory retrieval / goals / briefing-in-context logic
  unchanged.
- `process_telegram_message` — route the conversation, store the user row + assistant row in
  `message` under it (replacing the `conversation_message` writes), set `last_messaged`, bump
  `last_activity_at`. Notion-clarification early-return kept verbatim.
- Update the affected tests.

### Slice 3 — Briefing onto `message` + conversation
- `core/briefing/jobs.py` — the briefing row is written as a `message` (`type=briefing`) in the day's
  conversation (via the shared get-or-create).
- `core/briefing/context.py::load_todays_briefing` — read the briefing `message` via the day's
  conversation (drop the `briefing_date`-on-message query).
- `core/feed/resolution.py::resolve_feed_message` → `resolve_message` (same atomic one-UPDATE), and
  `core/briefing/picks.py`, `api/v1/feed.py`, the Telegram briefing-callback in `core/telegram/jobs.py`
  retargeted to `message`.
- Update the affected tests.

### Slice 4 — Telegram conversation navigation (B-13)
- `/chats` → inline-keyboard list, 20/page, ◀ ▶ (reuse `build_inline_keyboard`); tap opens a
  conversation (last 20 turns, paginate); `/reset` → `last_messaged_conversation_id`.
- Selecting sets `active_conversation_id` (transient); sending clears/overrides per decision 2026-11-19.
- Proactive-push **notification line** (tap → snap to today's conversation).
- Tests for list/select/paginate/reset + the active-head transitions.

### Slice 5 — Drop the old tables + dead code *(cleanup)*
- Migration: DROP `conversation_message`, `feed_message`.
- Remove `cleanup_expired_conversation_messages` + its cron (`core/worker.py`); delete the old
  models/schemas/CRUD (`conversation_message*`, `feed_message*`) once nothing imports them.
- Final `ruff`/`mypy`/`pytest` green; app + worker boot clean.

---

## 6. Flagged sub-decisions (small; default stands unless you say otherwise)
- Drop `briefing_date` from `message`, derive via conversation. **(default: drop)**
- One-daily-conversation-per-day via the existing briefing user-row lock, not a unique index. **(default: lock)**
- Keep the global `seq` identity as the cursor / future SSE id. **(default: keep)**
- In-app REST endpoints + SSE deferred to F1.2/F1.3. **(default: defer)**

## 7. How we build it together
Per slice: I write it, open the diff in this session, explain what changed and why with `file:line`
pointers, then **pause** for you to read (or push back) before the next slice. Any slice you'd rather
write yourself, say so — each slice above lists exactly which files and what goes in them, so you can
take the keyboard and I'll review.

## 8. Verification (per slice + at the end)
Project norm: migration applied to the real local Postgres and round-tripped (`downgrade -1` →
`upgrade head`), schema hand-verified via `psql \d`, a live create/read smoke test, plus
`uv run ruff check` / `uv run mypy src` / `uv run pytest` green and a real app+worker boot. Live model
behaviour stays mocked (N-12) — unchanged by this slice.
