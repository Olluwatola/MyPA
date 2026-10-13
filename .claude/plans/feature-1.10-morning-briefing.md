# Feature 1.10 — Morning briefing: implementation plan

Status: **BUILT 2026-10-07** (signed off with every recommendation). Uncommitted on
`feature/1.10-morning-briefing`. Tests 662/662 (515 before + 147 new), ruff clean, mypy 13 (the
D-07 baseline). Migration round-tripped on the real Postgres; D-05 reproduced live, then fixed;
live smoke test 18/18; app + worker walkthrough passed (catch-up, no double send, pick once,
follow-up retries → fixed reply). Build deviations are logged in `decisions-log.md` (2026-10-07):
`JSONB(none_as_null=True)` on the feed's JSON columns, `follow_up_queue` instead of a flag, and a
few small helpers with their own callers.
Written: 2026-10-07.
Branch: `feature/1.10-morning-briefing` (created) from `feature/F1.4-onboarding-wizard@46c33b0`.
Source of truth for scope: `decisions-log.md` 2026-10-07 rows and
`project-manager/feature-1.10-planning-prompt.md`. This plan doesn't reopen any of those choices.
§1 lists the things that were still open, with my recommendation for each.

---

## 0. What I checked before writing this

I re-read the real code and the installed packages rather than trusting the brief.

**Git.** `git log --oneline --graph --all` is one straight line ending at `46c33b0` (F1.4). The
working tree was clean. I created `feature/1.10-morning-briefing` from it.

**Alembic tip.** I read every migration's `revision` / `down_revision`. The chain is
`ffc94ea56c76 → b1e4f2a9c7d3 → b4020f135620 → 19fcd1375166 → a1d91b329ac8 → 116b6b923450 →
d4f8b2a6c910 → 65a11312d511 → c3a7e19d52f8 → e5d1a8c3b947`. F1.4 added no migration, so
**`e5d1a8c3b947` is still the tip.**

**Installed versions:** fastcrud 0.19.2, arq 0.26.3, SQLAlchemy 2.0.41, pydantic 2.12.5,
uuid6 2025.0.1, tzdata 2025.2, Python 3.12.10 (the project venv).

**Library facts this plan depends on** (read in `.venv` or run in the venv, not assumed):

| Question | Answer | What it means for us |
|---|---|---|
| FastCRUD cursor paging | `get_multi_by_cursor(cursor, limit, sort_column, sort_order, **filters)` sorts by **one** column and filters `col < cursor` (desc) or `col > cursor` (asc). `next_cursor` is the last row's value **only when the page is full**, else `None`. `if cursor:` means a cursor of `0` is ignored. The sort column must be in `schema_to_select`. | The cursor column must be unique, never 0, and in `FeedMessageRead`. A bigint identity starting at 1 fits exactly (§3.2). A full last page is followed by one empty page — that's FastCRUD's rule; documented on the route. |
| FastCRUD `create()` | Flushes, then `refresh()`es the row. | A database-generated column (the identity `seq`) is filled in on the returned row. |
| uuid7 order | `uuid6.uuid7()` keeps a module-level "last timestamp", so ids are only increasing **inside one Python process**. | The API and the worker are separate processes, so `id` can't be the feed's ordering key. |
| ARQ `_job_id` | `enqueue_job` returns `None` (does nothing) if a job **or a stored result** with that id exists. Results are kept for `keep_result` (default 3600 s). | A deterministic id stops double enqueues, and also blocks re-enqueue for 1 hour after the job finishes. §1.6 uses that as the retry rhythm after a failed day. |
| ARQ timeout | `asyncio.wait_for(task, timeout_s)`; on timeout the worker gets a `TimeoutError`, which goes to the "failed" branch (not retried), and the job's own code sees a `CancelledError` (not caught by `except Exception`). A function's `timeout=None` falls back to the worker's 300 s. The worker's "in progress" key lives `max(all timeouts) + 10` s. | **A job can't safely have no limit at all** (with no timeout anywhere, the in-progress key would live 10 s and a second worker could pick the job up). So "no time limit on Notion" means: no timeout *inside* the job around the Notion step; the job as a whole has `timeout=1800`. §1.4. |
| ARQ cron | `cron(..., unique=True)` by default: the job id is `name:<run time>`, so with two workers each tick runs once. Cron `max_tries` defaults to 1. | The scheduler cron is safe under two workers with no extra work. |
| ARQ `Retry` | Only `arq.Retry` is retried; a plain exception is a permanent failure (decisions-log 2026-09-09). `ctx["job_try"]` counts attempts. | Briefing and follow-up jobs raise `Retry` on LLM failure; the briefing job skips the Notion step when `job_try > 1`. |
| `zoneinfo` on this machine | `zoneinfo.TZPATH == ()` on Windows, so **all** zone data comes from the `tzdata` pip package, and in `uv.lock` `tzdata` is only pulled in by **faker, a dev dependency**. | Without a dev install, `ZoneInfo("Africa/Lagos")` would fail. §1.8 item 1: add `tzdata` as a real dependency. |
| DST (run in the venv) | New York 2026-03-08 02:30 (doesn't exist) → 07:30 UTC = 03:30 local. 2026-11-01 01:30 (happens twice) → 05:30 or 06:30 UTC by `fold`. Local midnight of a 23-hour day converts cleanly. `ZoneInfo("Not/AZone")` → `ZoneInfoNotFoundError`; `""` and `"../etc"` → `ValueError`; **`"utc"` (lower case) is accepted on Windows** (case-insensitive file lookup), but wouldn't be on Linux. | Times are compared on the local wall clock (§7.1), which handles both DST cases. Validation checks membership in `zoneinfo.available_timezones()` (exact spelling), not "does `ZoneInfo()` load". |

**Things in the code that matter here:**
- `users.timezone` exists (`String(50)`, default `"UTC"`), but **nothing validates it**:
  `UserCreate.timezone` accepts any string. So stored values may already be invalid.
- `briefing_time`, `last_briefing_sent_at` exist only in `erd.md`.
- `generate_conversation_reply(db, user_id) -> str` has **one caller**,
  `core/telegram/jobs.py::process_telegram_message`. It makes a plain-text `medium` call
  (no structured output).
- `process_telegram_message` sends a typed message to `_resolve_pending_clarification` **first**
  whenever a Notion clarification is pending (the oldest one, with no expiry). Such a message never
  reaches the chat reply step.
- `process_telegram_callback` answers the callback at the very top, with no text, then only handles
  `notion_goal:`.
- `core/notion/jobs.py::_reconcile_one_user(db, redis, connection)` already does the whole
  per-user re-check. Per-page and per-block errors are caught inside it; what can still escape is
  `decrypt_token`, `search_accessible_pages` (one HTTP call) and DB errors.
- `get_valid_access_token` writes a fresh, time-zone-aware `token_expires_at` whenever the token is
  within 2 minutes of expiry, which for a once-a-day read is almost always.
- **D-05 is real and sits on the briefing's path.** Six columns are still bare `Mapped[datetime]`
  (a naive `DateTime` on the SQLAlchemy/asyncpg side), while their migrations made them
  `timestamptz`: `integration_connection.connected_at`, `token_expires_at`, `revoked_at`,
  `watch_expires_at` and `telegram_link.linked_at`, `last_failure_at`. This is exactly the pattern
  that raised `asyncpg DataError` on real inserts in 1.7. See §1.8 item 3.
- `memory_extraction_record` has `source_type` `conversation | email | calendar | notion` and an
  index on `user_id` only.
- `load_open_goals` selects `id, title, description, horizon` (open, not deleted, newest first,
  cap 30).
- `with_etag` (`core/utils/etag.py`) is the shared ETag helper (N-38).
- Exceptions come from FastCRUD; `DuplicateValueException` is a 422.

---

## 1. Answers to the open questions

These are my recommendations. Tola makes the final call on each one.

### Q1. The feed table: name, shape, option ids, resolution, cursor

**Table `feed_message`** — one row per message in the in-app feed. Full columns in §3.2. In short:

| Group | Columns | Notes |
|---|---|---|
| Identity / order | `id` (uuid7, PK, like every table), `seq` (bigint identity, unique), `created_at`, `updated_at` | `seq` is the ordering key and the cursor. |
| Who / what | `user_id`, `role` (`assistant` \| `user`), `type` (`text` \| `briefing` \| `interrupt` \| `task_confirmation` \| `scouring_suggestion`), `channel` (`in_app` \| `telegram`) | `type` is what the frontend switches on (frontend PRD §5.1). |
| Content | `content` (plain text, always filled), `payload` (JSONB, type-specific), `options` (JSONB list of buttons) | `content` is what Telegram gets and what a screen reader can read; `payload` is the structured version for the card. |
| Threading | `reply_to_id` (→ `feed_message.id`, `ON DELETE SET NULL`) | A follow-up points at the briefing it answers. |
| Briefing day | `briefing_date` (date, only for briefings) | Used for "today's briefing". |
| Resolution | `resolved_at`, `resolved_option_id`, `resolved_text`, `resolved_channel` | `resolved_at IS NOT NULL` = answered. |

**Option ids:** short strings `"1"`, `"2"`, `"3"`, **given by code** in the order the AI listed
them, never by the AI. They never change, because a row's options are written once. Each option is
`{"id": "2", "label": "Deadline first", "detail": "Finish the proposal intro before your 11:00 call."}`.

**Resolution rules:**
- Tap (Telegram button or in-app pill): `resolved_option_id` set, `resolved_text` empty.
- Typed reply that picks a direction: `resolved_option_id` set **and** `resolved_text` = the user's
  own words.
- Typed reply with their own plan: `resolved_option_id` empty, `resolved_text` = their words.
- Resolved once only: the write is `UPDATE … WHERE id = :id AND resolved_at IS NULL` (§7.6). The
  database itself makes the second attempt a no-op, even if two arrive at the same moment.

**The user's side of a pick isn't a separate row.** The frontend PRD (§5.1.2) shows the chosen
option as an outgoing bubble in place of the pills. The frontend can draw that bubble from the
briefing's own `resolved_*` fields, so there's one source of truth and nothing to keep in sync.

**Cursor: `seq`, a `BIGINT GENERATED ALWAYS AS IDENTITY` column.**
- History: `GET /feed?before=<seq>&limit=30`, newest first (`seq < before`, `ORDER BY seq DESC`).
  The response carries `next_before`.
- The later SSE stream (rest of B-04) uses the **same number**: each event's `id:` is the row's
  `seq`, and a reconnect with `Last-Event-ID: 812` replays `seq > 812 ORDER BY seq ASC`. One
  column, one order, for both.
- Why not `created_at`: two rows can share a timestamp, and the API and the worker have their own
  clocks. Why not `id` (uuid7): it's only increasing inside one process (§0).
- One honest caveat, for the SSE work later: Postgres hands out identity numbers when a row is
  inserted, not when it's committed. A row that got 811 but commits just after 812 was streamed
  could be missed by a strict `> 812` replay. The usual fix — replay a small overlap and let the
  client skip ids it already has — belongs to the SSE feature. Logged as an open item (N-48), not
  built now.

### Q2. Where do briefing-specific fields go?
**Recommendation: generic columns for everything every type shares (content, options,
resolution), one JSONB `payload` for the briefing's own structured content, and one real column,
`briefing_date`.**

- `payload` for a briefing (`BriefingPayload`, §5.1): the "what changed" bullets, whether it was a
  quiet day, the start of the "what changed" window, and a small snapshot of today's calendar
  (start, end, title). The snapshot is what lets the follow-up say "your first meeting is at 11"
  without calling Google again.
- `briefing_date` is a real column because we look it up ("today's briefing", in the chat reply,
  the today route and the pick check). Nothing ever searches *inside* `payload`, so JSONB is enough
  there.
- Why not a child `briefing` table: every history page would need a join, and the resolution state
  would live in two places (the feed row for interrupts, a child table for briefings). Later
  interrupts and Scouring messages fit the same row shape with their own `payload`.
- The payload is typed in the API (`payload: BriefingPayload | None`), so the generated frontend
  types show its shape. 1.11/1.12 add their payload types to that union.

### Q3. How does the chat reply step see today's briefing?
**Recommendation: don't copy the briefing into `conversation_message`. `generate_conversation_reply`
reads today's briefing from `feed_message` itself and adds it as a system message.**

Why:
- The chat step only reads the last 10 `conversation_message` rows. After a few messages a copied
  briefing would drop out of view, and the reply step would forget it exists.
- The typed-pick check needs the option ids and the answered/unanswered state. Only the feed row
  has those.
- It's one indexed query (`user_id`, `briefing_date`), done whatever the chat volume.

What the system message says (§11): when it was sent, the "what changed" lines, the numbered
directions, and either "waiting for the user's choice" or "the user picked [2] Deadline first on
Telegram ('their words')".

**Follow-ups are copied into `conversation_message`** (role `assistant`, on the pick's channel).
They're normal chat turns the user just read on Telegram or in the app, so "what did you just
say?" should see them in recent history like any other reply.

### Q4. Sharing the Notion re-check with the daily cron, and skipping briefing users
**Recommendation:**
- In `core/notion/jobs.py`, rename `_reconcile_one_user(db, redis, connection)` to
  `reconcile_notion_connection(db, redis, connection)` (public, same body). Add
  `reconcile_notion_for_user(db, redis, user_id) -> bool`: it loads the user's active
  `notion_connection` (`revoked_at=None`) and calls the function above. It returns `False` when
  the user has no Notion. The daily cron and the briefing both call the same function.
- **The daily 05:00 cron skips users with `briefing_enabled = true`.** One extra query
  (`SELECT id FROM users WHERE briefing_enabled`) builds a set, and the loop skips those
  connections. It keeps its 30-day active-user gate for everyone else.
- **The briefing re-check has no active-user gate.** The briefing is about to use the data, which
  is the whole point of the PRD's "just-in-time" fetch (§6.5).
- **It runs in its own DB session.** If it fails halfway with a database error, it can't leave the
  briefing's own session in a broken state. On any exception: log it, and carry on with the data we
  have (decided 2026-10-07).
- **Only on the first try.** On an ARQ retry (`job_try > 1`, after an LLM failure) the Notion step
  is skipped, because it already ran minutes earlier.
- **"No time limit"**, read honestly against ARQ (§0): there's no timeout around the Notion step
  itself, but the job as a whole must have one, so it gets `timeout=1800` (30 min, the
  `run_onboarding_ingestion` value). If a Notion re-check plus the rest ever takes more than 30
  minutes, the job fails without saving anything. The scheduler then starts it again about an
  hour later (Q6). That second run is much faster, because blocks the first run already processed
  stop at the stage-1 timestamp check (they still have to be fetched again, though). Tola chose
  "freshness over punctuality"; this keeps that, with 30 minutes as the most a single attempt can
  take.

### Q5. The "what changed" window
**Recommendation:**
- Normal day: since `last_briefing_sent_at`.
- First briefing ever (`last_briefing_sent_at` is empty): the last 24 hours
  (`BRIEFING_FIRST_LOOKBACK_HOURS`).
- After a gap (briefing turned off for a while, or a long outage): since the last briefing, but
  **never more than 7 days back** (`BRIEFING_MAX_LOOKBACK_DAYS`). The prompt gives the AI the start
  date, so it can say "since last Tuesday". Every list is capped anyway (Q9), so a long gap can't
  blow up the prompt.

### Q6. Cron interval and the "one per day" guard
**Cron: every 5 minutes** (`minute={0, 5, …, 55}`, `unique=True`). A briefing within 5 minutes of
the chosen time still feels on time. Each tick is one small query over briefing-enabled users plus
some time-zone maths in Python. Every minute would be 5× the scans for no real benefit, and 15
minutes would feel late. A user who picks 07:32 gets it by 07:35 (the settings route says "within
5 minutes after the time you pick").

**When is a user due?** (one helper, `is_briefing_due`, §7.1): the briefing is on, **and** the
local wall-clock time is at or past `briefing_time`, **and** `last_briefing_sent_at` is earlier than
the start of the user's **current local day** (or empty). This gives:
- **Catch-up the same day:** worker down 07:00–15:00 → the 15:05 tick finds 15:05 ≥ 07:00 and
  nothing sent today → sends. At 00:05 the next day, 00:05 < 07:00 → not due, so yesterday's
  briefing is never sent the next day.
- **DST:** a 02:30 briefing on the day clocks jump 02:00 → 03:00 is sent at the 03:00 tick
  (03:00 ≥ 02:30). On the day 01:30 happens twice, the first 01:30 sends, and the second finds one
  already sent.
- **Time zone changed mid-day:** "since the start of the *current* local day" is checked in the new
  zone. A user who got a Lagos briefing at 07:00 and flies to New York doesn't get a second one on
  the same New York date.
- **Time changed mid-day:** moved later after today's briefing → nothing more today; moved later
  before it → waits for the new time; moved earlier past now → the next tick sends.

**Job id:** `briefing:{user_id}:{local_date}:{HHMM}` (the time is in the id). A briefing job that
starts, finds the user's new time hasn't come yet, and returns without sending leaves a stored
result for an hour. Without the time in the id, that result would block the re-enqueue at the new
time for up to an hour.

**The real guard is in the database, safe with two workers** (§7.5): the final write happens in one
transaction that **locks the user row** (`SELECT … FOR UPDATE`), checks the rule above again, then
inserts the briefing and sets `last_briefing_sent_at`. A second worker doing the same user waits
on the lock, then sees the new `last_briefing_sent_at` and stops (it only loses its own LLM work).
The deterministic job id just makes that rare.

**Why not a unique index on `(user_id, briefing_date)`** (the prompt's other example): it would
wrongly block a real briefing after a westward time-zone change. A Lagos user gets the 7 October
briefing at 07:00 Lagos (06:00 UTC), then moves to Honolulu, where it's still 6 October. On their
local 7 October at 07:00 Honolulu (17:00 UTC), that's a new local day, and the lock check correctly
allows it. A unique index on the date label would reject it, so the user would get no briefing that
day. So `briefing_date` gets a plain (non-unique) index.

**After a failed day** (the LLM is down for every try): the job tried 3 times (§7.5), then failed.
Its stored result blocks the same id for an hour (ARQ's default `keep_result`), and after that the
next tick tries again. So a broken day costs about 3 attempts an hour, not one every 5 minutes. A
recovered LLM gets the briefing out within the hour.

### Q7. What if the follow-up LLM call fails after a pick?
**The pick is saved first, in its own committed write.** Nothing after it can undo it.
- **Tap (Telegram or in-app):** the follow-up is its own ARQ job, `send_briefing_follow_up`
  (`max_tries=3`, the usual backoff). If the last try also fails, it sends a **fixed, non-AI
  reply** instead of nothing: "Got it — Deadline first. Good luck today." (or, for their own plan,
  "Got it — I'll keep your plan in mind today."). The user always gets an answer.
- **Typed (Telegram):** the follow-up *is* the chat reply (one call). If that call fails, the AI
  never said whether it was a pick, so nothing is saved. That's today's behaviour for a failed turn
  (the user sends again; decisions-log 2026-09-14).
- The follow-up job is idempotent: it stops if a follow-up row for that briefing already exists.

### Q8. Things in the code that contradict the brief (flagged, not papered over)
1. **`tzdata` is only a dev dependency (through faker).** On Windows (and on slim Linux images
   without system zone files) the briefing would crash outside a dev install. **Fix: add
   `tzdata>=2025.2` to `[project] dependencies`.**
2. **Stored time zones were never validated.** The scheduler mustn't crash on a bad stored value:
   it uses UTC for that user and logs a warning (§7.1). New values are validated on
   `PATCH /briefing/settings` **and** on `POST /register` (`UserCreate.timezone`), with the same
   check (exact IANA name from `available_timezones()`).
3. **D-05 is on the briefing's path, so I recommend fixing it in 1.10** (like D-08 in 1.9). The
   calendar read refreshes the Google token and writes an aware `token_expires_at` into a column the
   model says is naive. The expected result is the 1.7 `DataError`, which the briefing's "Google
   failed → carry on" rule would swallow, **so every briefing would quietly have no calendar**. The
   same goes for the Telegram send: a failed send writes `last_failure_at`, which would raise
   `DataError` instead of `Retry`, so the retry would never happen. The fix is model-only: add
   `DateTime(timezone=True)` to the six columns in §0. **No migration**, since the columns are
   already `timestamptz`. The live smoke test reproduces the failure first, then proves the fix
   (§15.2).
4. **A pending Notion clarification swallows typed messages.** If one is pending, every Telegram
   message goes to the clarification path, so a typed pick can't happen. That's 1.7 behaviour, and
   changing the order is out of scope. Logged as a non-blocking open item (N-49). Taps still work.
5. **`generate_conversation_reply` returns plain text today.** The structured version (reply +
   optional pick) is used **only when today's briefing is still unanswered**; otherwise the call is
   exactly as now. The return type changes to a small `ConversationReply` dataclass (one caller).
6. **ARQ can't run a job with no limit** (§0). See Q4 for what "no time limit" becomes.
7. **Briefing users skip the active-user gate**, so a long-dormant user with the briefing on still
   gets a daily `high` call and a Notion re-check. Fine for Phase 1. Logged as a non-blocking cost
   item (N-50).
8. **`process_telegram_callback` answers the tap before it knows what it was.** To show "Picked:
   Deadline first" or "You already picked …", the answer moves into each branch (the Notion branch
   keeps its behaviour).
9. **PRD §6.6: the pick "updates that day's working plan".** There's no plan object, and the
   2026-10-07 decision is "no data changes". Nothing to build; noted so no one goes looking for it.
10. **PRD §8 suggests Redis `@cache` for "today's briefing".** Not used. ETag + one indexed query is
    enough, and it avoids clearing a cache on every pick.
11. **Frontend PRD §5.1.4: replies come over SSE, not in the POST response.** There's no SSE yet.
    So the pick endpoint answers at once with the resolved briefing, and the follow-up shows up in
    `GET /feed` a few seconds later. F1.2 will refetch until F1.3 adds the stream.
12. **Ordinary chat text is not written to the feed in 1.10.** Raw chat text has a deliberate
    7-day privacy limit (decisions-log 2026-09-14), while feed rows are kept long-term (2026-10-07).
    Writing normal Telegram chat into the feed would quietly keep it forever, against that earlier
    decision. In 1.10 the feed holds briefings and their follow-ups only. Whether ordinary `text`
    rows live in the feed, and for how long, is a call for the rest of B-04 (the POST endpoint).
    Logged as a non-blocking open item (N-51). Until then F1.2's history shows briefings and
    follow-ups, not the whole chat.

### Q9. Bounds on every list (all in config, §4)
| Input | Cap | Order |
|---|---|---|
| Memory-record summaries since the window (email, calendar, notion; not conversation — the user knows what they said) | 20, each cut to 300 characters | newest first |
| Tasks created since the window / tasks done since the window | 20 each | newest first |
| Goals created since the window / goals done since the window | 20 each | newest first |
| Today's calendar events | 30 | by start time |
| Open tasks (not deleted) | 40, plus a line "and N more open tasks" from one `count` | overdue first, then by due date, no date last, then newest |
| Open goals with activity | 30 (the existing `GOAL_CONTEXT_MAX_OPEN_GOALS`) | newest first (the shared loader) |

Rough worst case: about 5,000 input tokens on one `high` call per user per day. As in 1.8/1.9, a
query that hits its cap logs a warning.

"Done since …" uses `updated_at` as the stand-in for a completion time (no `completed_at` column;
same accepted shortcut as 1.8's dedup). Any later edit to a done task moves it too.

### Q10. Quiet days
- **Nothing at all to talk about** (no changes, no events, no open tasks, no open goals — usually a
  brand-new user): **no LLM call.** A fixed short text ("Nothing new since your last briefing, and
  nothing on your calendar today. Enjoy the quiet day.") with no buttons. `payload.quiet_day =
  true`.
- **Quiet but not empty** (nothing new, nothing due, but open tasks or goals exist): the normal
  call. The prompt tells the AI to keep it to one short line of "what changed" and still give 2
  light directions from the open tasks/goals.

### Q11. Smaller calls (recommendations, easy to flip)
1. **Only today's briefing can be answered.** A tap on an older Telegram button gets "That
   briefing is from an earlier day." Directions for a past day are stale, and a late pick would be
   a confusing decision record.
2. **Telegram buttons stay on the message after a tap.** Removing them needs a new
   `editMessageReplyMarkup` client call and the message id. A second tap is already answered with
   "You already picked …". Easy to add later.
3. **The pick endpoint is generic** (`POST /feed/{id}/response`), so 1.11's interrupts can reuse it.
   In 1.10 any non-briefing row returns 400.
4. **Already answered → 200 with `accepted: false`** and the row as it is (the earlier pick), not
   an error. A double-click on a pill isn't a failure, and the client can see what was kept.
5. **Follow-up tier `medium`**, the same as chat replies (one or two sentences; `high` is overkill).
   The briefing itself stays `high` (decided).
6. **`briefing_telegram_enabled` defaults to `true`**, and nothing is sent while Telegram isn't
   linked. It's read in exactly one place (`_deliver_to_telegram`, §7.5), so 1.13 can replace it
   with the per-type switch by changing that one line plus a migration.
7. **Existing users get the briefing switched on** (`server_default true`), matching "default on".
   On a dev machine with the worker running and no LLM key (N-12), that means one failed attempt
   per user every hour. That's harmless, but expect the log lines.
8. **No feed retention or delete** in 1.10. "View/delete stored memory" (N-34, Privacy) will have
   to include `feed_message`. Noted on N-34.

---

## 2. Summary of the build (in order)

| Step | What | Files |
|---|---|---|
| 1 | Dependency | `backend/pyproject.toml` (+ `uv.lock`): `tzdata>=2025.2` |
| 2 | Migration + models | `src/migrations/versions/f3c8a1d6b2e4_morning_briefing.py` (new), `models/feed_message.py` (new), `models/user.py`, `models/__init__.py`; D-05: `models/integration_connection.py`, `models/telegram_link.py` |
| 3 | Config | `core/config.py` (`BriefingSettings`, Notion comment) |
| 4 | Schemas | `schemas/feed_message.py` (new), `schemas/briefing.py` (new), `schemas/conversation_message.py`, `schemas/user.py` |
| 5 | CRUD | `crud/crud_feed_messages.py` (new) |
| 6 | Feed logic | `core/feed/__init__.py`, `core/feed/resolution.py` (new) |
| 7 | Briefing logic | `core/briefing/__init__.py`, `schedule.py`, `inputs.py`, `compose.py`, `context.py`, `picks.py`, `jobs.py` (new); `core/goals/context.py` (2 extra columns) |
| 8 | LLM | `core/llm/briefing.py`, `core/llm/briefing_follow_up.py` (new); `core/llm/conversation.py` |
| 9 | Routes | `api/v1/feed.py`, `api/v1/briefing.py` (new), `api/v1/__init__.py` |
| 10 | Notion | `core/notion/jobs.py` |
| 11 | Telegram | `core/telegram/jobs.py` |
| 12 | Worker | `core/worker.py` |
| 13 | OpenAPI | `web/openapi.json`, `web/src/lib/api/schema.d.ts` |
| 14 | Tests | §14 |
| 15 | Verify + update `project-manager/` + `erd.md` | §15 |

---

## 3. Migration + models

### 3.1 New migration: `f3c8a1d6b2e4_morning_briefing.py`
(The id is only a suggestion; `down_revision` is what matters.) `revision = "f3c8a1d6b2e4"`,
`down_revision = "e5d1a8c3b947"`. Hand-written, like every other one. One migration for both changes,
the same as the one-migration-per-slice precedent.

`upgrade()`:

| Table | Change | Detail |
|---|---|---|
| `users` | add `briefing_enabled` | `sa.Boolean()`, NOT NULL, `server_default=sa.text("true")` |
| `users` | add `briefing_time` | `sa.Time()`, NOT NULL, `server_default=sa.text("'07:00'")` |
| `users` | add `briefing_telegram_enabled` | Boolean, NOT NULL, `server_default=true` |
| `users` | add `last_briefing_sent_at` | `sa.DateTime(timezone=True)`, nullable |
| `feed_message` | create | columns below |

`feed_message` columns:

| Column | Type | Null | Default / note |
|---|---|---|---|
| `id` | `UUID` | no | PK, `server_default=gen_random_uuid()` (same as every table; the ORM sends uuid7) |
| `seq` | `BigInteger`, `sa.Identity(always=True)` | no | `UniqueConstraint("seq", name="uq_feed_message_seq")` |
| `user_id` | `UUID` | no | FK `users.id` `ON DELETE CASCADE` |
| `role` | `String(10)` | no | `assistant` \| `user` |
| `type` | `String(30)` | no | the five feed types |
| `channel` | `String(20)` | no | `in_app` \| `telegram` |
| `content` | `Text` | no | |
| `payload` | `JSONB` | yes | |
| `options` | `JSONB` | yes | |
| `reply_to_id` | `UUID` | yes | FK `feed_message.id` `ON DELETE SET NULL` |
| `briefing_date` | `Date` | yes | |
| `resolved_at` | `DateTime(timezone=True)` | yes | |
| `resolved_option_id` | `String(20)` | yes | |
| `resolved_text` | `Text` | yes | |
| `resolved_channel` | `String(20)` | yes | |
| `created_at` | `DateTime(timezone=True)` | no | `server_default=current_timestamp(0)` |
| `updated_at` | `DateTime(timezone=True)` | yes | |

Indexes:
- `ix_feed_message_user_id_seq` on `(user_id, seq)`: the history page and the future SSE replay.
  It also covers the FK.
- `ix_feed_message_user_id_briefing_date` on `(user_id, briefing_date)` with
  `postgresql_where=sa.text("type = 'briefing'")`, **not unique** (Q6).
- `ix_feed_message_reply_to_id` on `reply_to_id`: the follow-up job's "does a follow-up exist?"
  check.

`downgrade()` drops the table (indexes go with it), then the four `users` columns, in reverse order.

### 3.2 `models/feed_message.py` (new)
```
class FeedMessage(Base, UUIDMixin, TimestampMixin):
    __tablename__ = "feed_message"
    __table_args__ = (Index(... the three above ...),)

    seq: Mapped[int] = mapped_column(BigInteger, Identity(always=True), unique=True, init=False)
    user_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"))
    role: Mapped[str] = mapped_column(String(10))       # assistant | user
    type: Mapped[str] = mapped_column(String(30))       # text | briefing | interrupt | task_confirmation | scouring_suggestion
    channel: Mapped[str] = mapped_column(String(20))    # in_app | telegram
    content: Mapped[str] = mapped_column(Text)
    payload: Mapped[dict | None] = mapped_column(JSONB, nullable=True, default=None)
    options: Mapped[list | None] = mapped_column(JSONB, nullable=True, default=None)
    reply_to_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), ForeignKey("feed_message.id", ondelete="SET NULL"), nullable=True, default=None)
    briefing_date: Mapped[date | None] = mapped_column(Date, nullable=True, default=None)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True, default=None)
    resolved_option_id: Mapped[str | None] = mapped_column(String(20), nullable=True, default=None)
    resolved_text: Mapped[str | None] = mapped_column(Text, nullable=True, default=None)
    resolved_channel: Mapped[str | None] = mapped_column(String(20), nullable=True, default=None)
```
Docstring: what the feed is (the permanent in-app store, B-04 parts 2 and 4), that `seq` is the
order and the cursor (and why not `id`/`created_at`), the resolution rules, that it's **not**
soft-deleted and has no retention yet (Q11.8), and that ordinary chat text isn't stored here yet
(Q8.12). No `relationship()` (global convention).

`init=False` on `seq` because Postgres generates it (`GENERATED ALWAYS` rejects a sent value), and
FastCRUD's `create()` refreshes the row, so the value comes back (§0).

Register it in `models/__init__.py` (Alembic's metadata and `create_tables_on_start` need it).

### 3.3 `models/user.py`
```
briefing_enabled: Mapped[bool] = mapped_column(Boolean, server_default=text("true"), default=True)
briefing_time: Mapped[time] = mapped_column(Time, server_default=text("'07:00'"), default=time(7, 0))
briefing_telegram_enabled: Mapped[bool] = mapped_column(Boolean, server_default=text("true"), default=True)
last_briefing_sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True, default=None)
```
`briefing_time` is a **local wall-clock** time in `users.timezone`. The comment on `timezone`
changes from "Needed later for…" to "IANA name; validated on write (schemas/user.py). Drives the
briefing schedule."

### 3.4 D-05 fix (model-only, no migration)
`models/integration_connection.py`: `connected_at`, `token_expires_at`, `revoked_at`,
`watch_expires_at` → `mapped_column(DateTime(timezone=True), …)` keeping their nullability and
defaults. `models/telegram_link.py`: `linked_at`, `last_failure_at` the same. Point each docstring at
the `notion_connection.py` explanation, like the Notion models do. The migrations already created
`timestamptz` columns (checked), so nothing changes in the database.

---

## 4. Config — `core/config.py`

A new mixin, added to `Settings(...)` after `GoalSettings`:
```
class BriefingSettings(BaseSettings):
    # Morning briefing (Feature 1.10). "What changed" window: since the last briefing, at most
    # BRIEFING_MAX_LOOKBACK_DAYS back; the first briefing looks back BRIEFING_FIRST_LOOKBACK_HOURS.
    BRIEFING_FIRST_LOOKBACK_HOURS: int = 24
    BRIEFING_MAX_LOOKBACK_DAYS: int = 7
    # Caps on what goes into the one `high` briefing call (decided 2026-10-07: "bound every list").
    BRIEFING_MAX_CHANGE_RECORDS: int = 20
    BRIEFING_SUMMARY_MAX_CHARS: int = 300
    BRIEFING_MAX_CHANGED_ITEMS: int = 20
    BRIEFING_MAX_CALENDAR_EVENTS: int = 30
    BRIEFING_MAX_OPEN_TASKS: int = 40
    # "Goal activity" = tasks done per open goal in this window (decided 2026-10-07).
    BRIEFING_GOAL_ACTIVITY_DAYS: int = 7
```
Open goals reuse `GOAL_CONTEXT_MAX_OPEN_GOALS`.

`NotionSettings.NOTION_RECONCILIATION_ACTIVE_WINDOW_DAYS` comment rewritten: it now gates only the
daily cron, which covers users with the briefing **off**. Briefing users are re-checked just before
each briefing (the PRD's real just-in-time trigger), with no active-window gate.

Job constants live next to their jobs (like `ONBOARDING_JOB_TIMEOUT_SECONDS`), in
`core/briefing/jobs.py`: `BRIEFING_JOB_TIMEOUT_SECONDS = 1800`, `BRIEFING_MAX_TRIES = 3`,
`BRIEFING_FOLLOW_UP_MAX_TRIES = 3`.

---

## 5. Schemas

### 5.1 `schemas/feed_message.py` (new)
| Schema | Fields / notes |
|---|---|
| `FeedMessageType`, `FeedRole`, `FeedChannel` | `Literal[...]` of the values in §3.2 |
| `FeedOption` | `id: str`, `label: str`, `detail: str \| None = None` |
| `CalendarEventSnapshot` | `title: str`, `start: datetime \| None`, `end: datetime \| None`, `all_day: bool` (start/end in the user's zone, ISO strings in JSON) |
| `BriefingPayload` | `what_changed: list[str]`, `quiet_day: bool`, `changes_since: datetime`, `calendar_status: Literal["ok", "not_connected", "failed"]`, `calendar: list[CalendarEventSnapshot]` |
| `FeedMessageBase` | `role`, `type`, `channel`, `content: str`, `payload: BriefingPayload \| None = None`, `options: list[FeedOption] \| None = None`, `reply_to_id: uuid \| None = None` |
| `FeedMessage` (internal) | `TimestampSchema, FeedMessageBase, UUIDSchema` + `seq: int`, `user_id`, `briefing_date: date \| None`, the four `resolved_*` |
| `FeedMessageCreate` | `FeedMessageBase`, `extra="forbid"`. **Not routed in 1.10** (users can't post yet); kept for the hierarchy and the future POST endpoint. Docstring says so. |
| `FeedMessageCreateInternal` | `FeedMessageBase` + `user_id`, `briefing_date: date \| None = None`. **`@field_serializer("payload", "options")` returning `model_dump(mode="json")`** — the D-08 lesson: FastCRUD dumps in Python mode, and the payload holds datetimes, which the asyncpg JSONB encoder rejects. |
| `FeedMessageUpdate` | `extra="forbid"`, no public fields; for FastCRUD's generic signature only (like `UserUpdate`) |
| `FeedMessageUpdateInternal` | the four `resolved_*` as optional; never instantiated (plain-dict convention) |
| `FeedMessageDelete` | stub, not routed |
| `FeedMessageRead` | `id`, `seq`, `role`, `type`, `channel`, `content`, `payload`, `options`, `reply_to_id`, `briefing_date`, `resolved_at`, `resolved_option_id`, `resolved_text`, `resolved_channel`, `created_at`. Flat resolution fields, because FastCRUD picks columns by schema field name and a nested `resolution` object would select nothing. `resolved_at != null` = answered (frontend PRD §5.1.2). |
| `FeedPageRead` | `data: list[FeedMessageRead]`, `next_before: int \| None` |
| `FeedResponseCreate` | `option_id: str \| None = None`, `text: Annotated[str \| None, Field(min_length=1, max_length=2000)] = None`, `extra="forbid"`, `@model_validator(mode="after")`: exactly one of the two |
| `FeedResponseRead` | `accepted: bool`, `message: FeedMessageRead` |

### 5.2 `schemas/briefing.py` (new)
| Schema | Fields / notes |
|---|---|
| `BriefingDirectionDraft` (LLM) | `label: Annotated[str, Field(min_length=2, max_length=40, description="2-4 words, e.g. 'Deadline first'")]`, `detail: Annotated[str, Field(min_length=5, max_length=200, description="One sentence: what to start with and why")]` |
| `BriefingDraft` (LLM tool schema) | `what_changed: Annotated[list[Annotated[str, Field(max_length=200)]], Field(max_length=5)]`, `directions: Annotated[list[BriefingDirectionDraft], Field(min_length=2, max_length=3)]` |
| `BriefingSettingsRead` | `briefing_enabled: bool`, `briefing_time: time`, `timezone: str`, `briefing_telegram_enabled: bool`, `next_briefing_at: datetime \| None` (UTC; `None` when off) |
| `BriefingSettingsUpdate` | all four optional, `extra="forbid"`; `timezone: IanaTimezone \| None`; `briefing_time` → seconds/microseconds dropped by an `@field_validator`; `@model_validator(mode="after")` rejects an explicit `null` for any field (none is nullable), copying `TaskUpdate`'s pattern |
| `TodayBriefingRead` | `briefing: FeedMessageRead \| None`, `briefing_enabled: bool`, `next_briefing_at: datetime \| None` — lets F1.2 say "Your briefing arrives at 07:00" before it exists |

### 5.3 `schemas/conversation_message.py`
- `BriefingPickDraft`: `kind: Literal["option", "own_plan"]`, `option_id: str | None = None`.
- `ConversationReplyDraft` (the structured chat output, used only while today's briefing is
  unanswered): `reply: str`, `briefing_pick: BriefingPickDraft | None = None`.

### 5.4 `schemas/user.py`
- `IanaTimezone = Annotated[str, AfterValidator(_check_iana_timezone)]`: the value must be in
  `zoneinfo.available_timezones()` (exact spelling; cached in a module-level `frozenset` on first
  use), else `ValueError("Unknown time zone. Use an IANA name such as 'Africa/Lagos'.")`.
- `UserCreate.timezone: Annotated[IanaTimezone, Field(default="UTC", examples=["Africa/Lagos"])]`.

---

## 6. CRUD — `crud/crud_feed_messages.py` (new)
```
CRUDFeedMessage = FastCRUD[FeedMessage, FeedMessageCreateInternal, FeedMessageUpdate,
                           FeedMessageUpdateInternal, FeedMessageDelete, FeedMessageRead]
crud_feed_messages = CRUDFeedMessage(FeedMessage)
```
Comment: not soft-deletable; every read is scoped by `user_id`; resolution goes through
`core/feed/resolution.py` (atomic), never `crud.update()`.

---

## 7. Core logic

### 7.1 `core/briefing/schedule.py`: time-zone maths (used by the cron, the job, the routes, the chat step)
```
def user_zone(tz_name: str) -> ZoneInfo
```
`ZoneInfo(tz_name)`; on `ZoneInfoNotFoundError` / `ValueError`, log a warning and return UTC
(stored values were never validated, Q8.2).
```
def local_day_start_utc(local_now: datetime) -> datetime
```
`datetime.combine(local_now.date(), time(0), tzinfo=local_now.tzinfo).astimezone(UTC)`. Checked in
the venv: correct on 23- and 25-hour days. Where midnight itself is skipped, it gives the first
real instant of the day.
```
def sent_today(last_sent_at: datetime | None, local_now: datetime) -> bool
def is_briefing_due(user: Mapping[str, Any], now_utc: datetime) -> bool
```
`briefing_enabled and local_now.time() >= briefing_time and not sent_today(...)`. **Comparing on
the local wall clock is what makes DST work** (Q6).
```
def next_briefing_at(user: Mapping[str, Any], now_utc: datetime) -> datetime | None
```
`None` if off; today's `briefing_time` if it hasn't passed and nothing was sent; otherwise
tomorrow's. Built with `datetime.combine(..., tzinfo=zone)` so DST days come out right.
```
def briefing_job_id(user_id, local_date, briefing_time) -> str   # "briefing:{id}:{date}:{HHMM}"
```

### 7.2 `core/briefing/inputs.py`: gathering everything in code
```
@dataclass(frozen=True)
class BriefingInputs:
    local_now: datetime            # user's zone
    changes_since: datetime
    change_records: list[dict]     # source_type, summary (cut), created_at
    tasks_created: list[dict]; tasks_done: list[dict]
    goals_created: list[dict]; goals_done: list[dict]
    calendar_status: Literal["ok", "not_connected", "failed"]
    calendar: list[CalendarEventSnapshot]
    open_tasks: list[dict]; open_tasks_not_shown: int
    goal_activity: list[dict]      # title, horizon, done_recent, open_count, days_since_activity

async def gather_briefing_inputs(db, user: dict, now_utc: datetime) -> BriefingInputs
def is_empty_day(inputs: BriefingInputs) -> bool   # Q10
```
Private helpers, one per section (plain SQLAlchemy `select`s, the 1.9 style, so D-07's
`get_multi` typing noise doesn't grow):
- `_change_window_start(user, now_utc)`: Q5.
- `_load_change_records`: `memory_extraction_record` with `user_id`, `created_at >= since`,
  `source_type IN ('email', 'calendar', 'notion')`, newest first, cap. Each summary cut to
  `BRIEFING_SUMMARY_MAX_CHARS`.
- `_load_changed_items(model, ...)` for tasks and goals: created since (`is_deleted = false`), and
  done since (`status = 'done' AND updated_at >= since AND is_deleted = false`).
- `_load_todays_calendar(db, user_id, local_now)`:
  `crud_integration_connections.get(user_id, type="calendar", provider="google", revoked_at=None)`.
  None → `not_connected`. Otherwise `get_valid_access_token` then
  `calendar_list_events(local_day_start_utc, next local day start)`, all inside one
  `try/except Exception` → log + `failed`. Events become `CalendarEventSnapshot` in the user's
  zone (`start.dateTime` or `start.date` → `all_day`), cut to the cap.
- `_load_open_tasks`: `status = 'open'`, `is_deleted = false`, ordered
  `due_date ASC NULLS LAST, created_at DESC`, cap, plus one `count()` for "not shown". Each row
  carries `title`, `due_date`, `urgency`, `effort_level`, `source`, and the goal's title (from the
  open-goal list loaded once; a task under a paused goal just shows no goal).
- `_load_goal_activity(db, user_id, goals, now_utc)`: `goals = await load_open_goals(db, user_id)`
  (the shared rule: open, not deleted), then **one** grouped query on `tasks`:
  `count(*) FILTER (WHERE status='done' AND updated_at >= now - 7d)`,
  `count(*) FILTER (WHERE status='open')`, `max(coalesce(updated_at, created_at))`,
  `WHERE user_id AND is_deleted = false AND goal_id IN (...) GROUP BY goal_id`. "Days since last
  activity" uses the newest of that max, the goal's own `updated_at` and its `created_at`.
  `load_open_goals` gains `Goal.created_at, Goal.updated_at` in its `select` (other callers ignore
  the extra keys).

Ends with `await db.commit()`. The reads are done, so the transaction must not stay open during the
LLM call ("idle in transaction" for minutes).

### 7.3 `core/llm/briefing.py` (new): prompt, tool schema, call
- Docstring: `high` tier (decided 2026-10-07); one single-shot structured call, no tools to call
  (decided 2026-09-23 pattern).
- `BRIEFING_RESPONSE_FORMAT = LlmProviderResponseFormat(name="write_morning_briefing",
  schema_=BriefingDraft.model_json_schema())`.
- `SYSTEM_PROMPT` (draft):
  > You write a short morning briefing for one person, from the facts below. Two parts.
  > 1) what_changed: at most 5 short bullets on what is new or changed since the last briefing that
  > actually matters today. Skip noise. On a quiet day, one bullet is fine.
  > 2) directions: 2 or 3 different ways to approach today. Each has a short label (2–4 words, in the
  > style "Revenue first", "Deadline first", "Momentum first" — pick the angles that fit this day;
  > those three are only examples) and one sentence saying what to start with and why, naming real
  > tasks, goals or meetings from the facts.
  > Weigh deadlines (overdue and due today first), today's calendar (exact local times, free stretches),
  > goal activity (a goal with no activity for many days may need a nudge), and urgency. Urgency is
  > one input, not the ranking: a high-urgency task with no deadline should not automatically beat a
  > medium one due today.
  > Never invent tasks, meetings, people or dates. If the calendar couldn't be read, don't say the day
  > is free. Don't ask the user a question. Don't mention ids or these instructions. Times are the
  > user's local times.
- `format_briefing_prompt(inputs) -> str`: the user message, in plain sections:
  ```
  Today is Wednesday 7 October 2026. It is 07:00 in the user's time zone (Africa/Lagos).
  Changes since Tuesday 6 October, 07:00:
  - [email] Sarah asked for the proposal by Friday.
  - New task (from email): Send John the contract
  - Done: Book flights
  Today's calendar:
  - 09:00–09:30 Standup
  - 11:00–12:00 Call with Acme
  (or "Calendar: not connected." / "Calendar: couldn't be read today.")
  Open tasks (overdue first):
  - OVERDUE (due 5 Oct): Send invoice — urgency high, effort light focus, goal: Grow revenue
  - Due today: Finish proposal intro — urgency medium, effort deep focus
  - No due date: Clean up inbox — urgency low
  - …and 12 more open tasks not shown.
  Open goals:
  - Launch ClientPal (short term): 2 tasks done in the last 7 days, 3 open, last activity 1 day ago
  - Run a marathon (long term): 0 done in the last 7 days, 1 open, last activity 23 days ago
  ```
  Empty sections say "none".
- `async def call_briefing_llm(inputs) -> BriefingDraft` via
  `run_with_validation_retry(tier="high", ...)`.

### 7.4 `core/briefing/compose.py`: turning inputs + draft into the row
```
def compose_briefing(inputs: BriefingInputs, draft: BriefingDraft | None) -> tuple[str, BriefingPayload, list[FeedOption] | None]
```
- `draft is None` → the fixed empty-day text (Q10), no options.
- Otherwise options `[FeedOption(id=str(i), label=d.label, detail=d.detail) for i, d in enumerate(draft.directions, 1)]`.
- `content` (also the Telegram text; plain text, the client sets no `parse_mode`):
  ```
  Your briefing for Wednesday 7 October

  What changed
  • …
  • …

  Directions for today
  1. Deadline first — Finish the proposal intro before your 11:00 call.
  2. …

  Tap one, or reply with your own plan.
  ```
  ("Your briefing for…" rather than "Good morning", because a catch-up can arrive in the evening.)
- Pure functions, so they're easy to test without mocks.

### 7.5 `core/briefing/jobs.py` (new): cron + briefing job + follow-up job
```
BRIEFING_JOB_TIMEOUT_SECONDS = 1800
BRIEFING_MAX_TRIES = 3
BRIEFING_FOLLOW_UP_MAX_TRIES = 3

async def enqueue_due_briefings(ctx) -> None                       # cron, every 5 min
async def run_morning_briefing(ctx, user_id: str, local_date: str) -> None
async def send_briefing_follow_up(ctx, feed_message_id: str) -> None
```
**`enqueue_due_briefings`:** one `select(User.id, User.timezone, User.briefing_time,
User.last_briefing_sent_at, User.briefing_enabled).where(User.briefing_enabled.is_(true()))`. For
each due user (`is_briefing_due`): `enqueue_job("run_morning_briefing", str(id),
local_date.isoformat(), _job_id=briefing_job_id(...))`. A user who errors (bad data) is logged and
skipped, never stopping the loop. Docstring: it scans every briefing user each tick, which is fine
at Phase 1 size; move the due check into SQL (`AT TIME ZONE`) if user count ever makes this slow.

**`run_morning_briefing`** (the order matters):
1. Open a session. `user = crud_users.get(id)`. Stop (return) if: no user; not
   `is_briefing_due(user, now)`; or the user's **current** local date ≠ `local_date` (the zone
   changed since enqueue; the cron enqueues the new day's id). This re-check also covers "turned
   off" and "time moved later" after the enqueue.
2. **Notion** (only when `ctx["job_try"] == 1`): in a **separate** `local_session()`,
   `await reconcile_notion_for_user(notion_db, ctx["redis"], user_id)` inside
   `try/except Exception` → `logger.exception(...)` and carry on (decided). No timeout around it.
3. `inputs = await gather_briefing_inputs(db, user, now)` (ends its read transaction, §7.2).
4. `draft = None if is_empty_day(inputs) else await call_briefing_llm(inputs)`. The LLM call is in
   `try/except Exception as exc: raise Retry(defer=_retry_delay_seconds(job_try)) from exc`.
5. `content, payload, options = compose_briefing(inputs, draft)`.
6. `row = await _save_briefing(db, user_uuid, local_date, content, payload, options, now)`. `None`
   means another worker already sent today's: log and return.
7. `await _deliver_to_telegram(db, ctx["redis"], user, row)`.

**`_save_briefing`**, the one-per-day guard (Q6):
```
locked = (await db.execute(
    select(User.last_briefing_sent_at, User.timezone).where(User.id == user_id).with_for_update()
)).one()
if sent_today(locked.last_briefing_sent_at, now.astimezone(user_zone(locked.timezone))):
    await db.rollback(); return None
row = await crud_feed_messages.create(db, object=FeedMessageCreateInternal(
    user_id=..., role="assistant", type="briefing", channel="in_app", content=..., payload=...,
    options=..., briefing_date=local_date), schema_to_select=FeedMessageRead, commit=False)
await db.execute(update(User).where(User.id == user_id).values(last_briefing_sent_at=now))
await db.commit()
```
The lock is held from the `SELECT … FOR UPDATE` until the commit, so the check and the two writes
are one atomic step. The in-app copy is committed **before** anything is sent to Telegram, so a
Telegram failure can't lose it (decided).

**`_deliver_to_telegram`:** only if `user["briefing_telegram_enabled"]` (**the one place this
switch is read**, Q11.6) and a `telegram_link` exists. `keyboard =
build_inline_keyboard([[(f"{o.id}. {o.label}", f"brf:{row['id']}:{o.id}")] for o in options])` (one
button per row; `None` when there are no options). Callback data is at most 42 bytes, under
Telegram's 64. `enqueue_job("send_telegram_message", chat_id, content, keyboard)`: the existing send
job with its 5 retries and channel-health counters.

**`send_briefing_follow_up`:**
1. Load the briefing row. Stop if it's missing or not resolved.
2. Stop if a follow-up already exists (`reply_to_id = id`, `role = 'assistant'`), which makes the
   job idempotent across retries.
3. `text = await call_briefing_follow_up_llm(row)` in `try`. On exception: if
   `job_try < BRIEFING_FOLLOW_UP_MAX_TRIES` → `raise Retry(...)`, else the fixed reply (Q7).
4. In one transaction: create the follow-up feed row (`type="text"`, `role="assistant"`,
   `channel=row["resolved_channel"]`, `reply_to_id=row["id"]`) **and** the mirrored
   `conversation_message` (Q3).
5. If `resolved_channel == "telegram"` and the link still exists → `send_telegram_message`. This
   isn't gated by `briefing_telegram_enabled`: the user just picked on Telegram, so the answer goes
   back there.

Known gap: a crash between step 4's commit and step 5's enqueue means a retry sees the follow-up
row and stops, so the Telegram copy is never sent (the in-app copy exists). It's rare and only
loses a short reply. Noted in the docstring, not engineered around.

### 7.6 `core/feed/resolution.py` (new): the atomic "answer once"
```
async def resolve_feed_message(db, message_id, user_id, *, option_id: str | None, text: str | None, channel: str) -> bool
```
A plain SQLAlchemy `update(FeedMessage).where(id, user_id, resolved_at IS NULL).values(...)
.returning(FeedMessage.id)`, then commit. Returns whether a row was updated. Not FastCRUD's
`update()`: that one counts first and updates second, so two concurrent picks could both pass its
check. Postgres re-checks the `WHERE` after waiting on the row lock, so only one wins here. It's
generic (no briefing knowledge) so 1.11 can reuse it.

### 7.7 `core/briefing/context.py`: "today's briefing" and how the chat sees it
```
async def load_todays_briefing(db, user: Mapping, now_utc: datetime) -> dict | None
```
`select(FeedMessage)` with `user_id`, `type = 'briefing'`, `briefing_date = <user's local today>`,
`ORDER BY seq DESC LIMIT 1` (uses the partial index).
```
def format_briefing_for_chat(briefing: dict, zone: ZoneInfo) -> str
```
The system-message text from Q3: "Today's morning briefing (sent 07:00): What changed: … Directions:
[1] Deadline first — … Status: waiting for the user's choice." or "The user picked [2] Deadline first
on Telegram ('…')."

Callers: the chat step (§11), `GET /briefing/today`, and the pick check (§7.8).

### 7.8 `core/briefing/picks.py`: one path for every pick
```
PickOutcome = Literal["accepted", "already_answered", "not_today", "invalid_option"]

async def record_briefing_pick(db, redis, user, briefing, *, option_id, text, channel, send_follow_up: bool) -> PickOutcome
```
1. `not_today` if `briefing["briefing_date"]` ≠ the user's local date now (Q11.1).
2. `invalid_option` if `option_id` isn't one of the row's option ids (a tap or the AI can only pick
   what was shown, the same rule as 1.9's goal ids).
3. `accepted = await resolve_feed_message(...)`. Otherwise `already_answered`.
4. If accepted and `send_follow_up`: `enqueue_job("send_briefing_follow_up", str(id),
   _job_id=f"briefing-follow-up:{id}")`.

```
async def apply_typed_pick(db, user, briefing, pick: BriefingPickDraft, *, user_text, reply_text, channel) -> PickOutcome
```
Calls `record_briefing_pick(option_id=pick.option_id if pick.kind == "option" else None,
text=user_text, send_follow_up=False)`. If accepted, it saves the chat reply as the follow-up feed
row (`reply_to_id` = the briefing). The reply text is already going to the user through the normal
chat path, so nothing else is sent. **The future in-app send-message endpoint calls exactly this
function** after its own `generate_conversation_reply` (the reuse the prompt asks for).

A typed pick that loses a race with a tap (`already_answered`) is logged. The reply already says
"Good call — …", which could mean a different option than the one stored. That's rare and harmless.

```
def parse_briefing_callback(data: str) -> tuple[UUID, str] | None   # "brf:<uuid>:<option id>"
```

### 7.9 `core/llm/briefing_follow_up.py` (new)
- Tier `medium` (Q11.5), plain text (`complete(..., max_tokens=200)`, no schema: one free-text
  answer).
- System prompt: "The user just chose how to approach their day from this morning's briefing. Reply
  with ONE short, focused next step (one or two sentences): what to start with right now, using exact
  times from today's calendar where useful. Warm and brief. Don't repeat the whole briefing, don't
  ask a question, don't invent tasks or meetings."
- User message: the briefing's directions, the picked option (or the user's own words), the
  calendar snapshot from `payload`, and the current local time.
- `async def call_briefing_follow_up_llm(briefing: dict, zone: ZoneInfo, now_utc: datetime) -> str`.

---

## 8. Routes

### 8.1 `api/v1/feed.py` (new): `router = APIRouter(prefix="/feed", tags=["feed"])`
| Route | Handler | Details |
|---|---|---|
| `GET ""` → 200, `FeedPageRead` | `read_feed` | Query: `before: Annotated[int \| None, Query(ge=1)] = None`, `limit: Annotated[int, Query(ge=1, le=100)] = 30`. `crud_feed_messages.get_multi_by_cursor(db, cursor=before, limit=limit, schema_to_select=FeedMessageRead, sort_column="seq", sort_order="desc", user_id=current_user["id"])` → `{"data": …, "next_before": next_cursor}`. `with_etag(...)`. Docstring: newest first (the screen shows them reversed); `next_before` is set whenever a page came back full, so the last page can be empty (FastCRUD rule, §0); the SSE stream will use the same `seq`. |
| `POST "/{message_id}/response"` → 200, `FeedResponseRead` | `write_feed_response` | `_get_owned_message` (404 before 403, like tasks/goals). `type != "briefing"` → `BadRequestException("This message can't be answered.")`. `outcome = await record_briefing_pick(..., channel="in_app", send_follow_up=True)`: `invalid_option` → 400 "That option isn't on this briefing."; `not_today` → 400 "That briefing is from an earlier day."; `already_answered` → `accepted=False`. Re-read the row and return `{"accepted": …, "message": row}`. |

`_get_owned_message` is used by this route only today, but 1.11's routes will need it; it's three
lines, the same as `_get_owned_task`.

### 8.2 `api/v1/briefing.py` (new): `router = APIRouter(prefix="/briefing", tags=["briefing"])`
| Route | Handler | Details |
|---|---|---|
| `GET "/today"` → 200, `TodayBriefingRead` | `read_todays_briefing` | `load_todays_briefing(db, current_user, now)` + `next_briefing_at`. `with_etag`. Not a 404 when there's none yet: the screen needs "arrives at 07:00". |
| `GET "/settings"` → 200, `BriefingSettingsRead` | `read_briefing_settings` | Straight from `current_user` (the full user row) + `next_briefing_at`. |
| `PATCH "/settings"` → 200, `BriefingSettingsRead` | `patch_briefing_settings` | `changes = body.model_dump(exclude_unset=True)`. If empty, return current settings. Otherwise `crud_users.update(db, object=changes, id=current_user["id"])` and build the response from `{**current_user, **changes}`. It doesn't read `update()`'s return value at all, so it can't hit D-06. Docstring: the briefing is sent within 5 minutes after `briefing_time`; changing the time zone changes it for the whole account. |

### 8.3 `api/v1/__init__.py`
Include `feed_router` and `briefing_router`.

---

## 9. Notion — `core/notion/jobs.py`
- `_reconcile_one_user` → **`reconcile_notion_connection`** (rename only), and new
  **`reconcile_notion_for_user(db, redis, user_id) -> bool`** (Q4).
- `reconcile_notion_pages`: after the active-user set, `briefing_user_ids = set((await
  db.execute(select(User.id).where(User.briefing_enabled.is_(true())))).scalars())`, and skip those
  connections. New docstring: no longer "a temporary substitute". It's the daily safety net for
  users with the briefing off; briefing users are re-checked just before each briefing.
- `_active_notion_user_ids` docstring: "a stated temporary substitute" → "the gate for the daily
  cron, which only covers users with the briefing off".
- `core/worker.py` cron comment updated the same way (§12).

---

## 10. Telegram — `core/telegram/jobs.py`

### 10.1 `process_telegram_callback`
```
if data.startswith("brf:"):
    await _handle_briefing_callback(ctx, user_id, chat_id, callback_query_id, data)
    return
await telegram_answer_callback_query(callback_query_id)   # moved down from the top (Q8.8)
... existing notion_goal: branch unchanged ...
```
`_handle_briefing_callback`: `parse_briefing_callback` (bad data → answer with no text, stop).
`crud_feed_messages.get(db, id=…, user_id=user_uuid)`, missing → toast "That briefing is no longer
available." `outcome = await record_briefing_pick(..., channel="telegram", send_follow_up=True)`,
then answer with a toast per outcome: "Picked: Deadline first" / "You already picked: Momentum
first" (or "your own plan") / "That briefing is from an earlier day." The toast is
`answerCallbackQuery`'s `text`, which the client already supports.

### 10.2 `process_telegram_message`
After the reply:
```
reply = await generate_conversation_reply(db, user_uuid)
if reply.briefing_pick is not None and reply.briefing is not None:
    try:
        await apply_typed_pick(db, user, reply.briefing, reply.briefing_pick,
                               user_text=text, reply_text=reply.text, channel="telegram")
    except Exception:
        logger.exception(...)   # a failed pick save must never stop the reply
... store reply.text in conversation_message and send it, exactly as today ...
```
The Notion clarification branch keeps running first (Q8.4). The lock, extraction and retry
behaviour don't change.

---

## 11. Chat replies — `core/llm/conversation.py`
```
@dataclass(frozen=True)
class ConversationReply:
    text: str
    briefing: dict | None                 # today's briefing the reply step saw
    briefing_pick: BriefingPickDraft | None

async def generate_conversation_reply(db, user_id) -> ConversationReply
```
1. As today: recent history, memories, open goals.
2. `user = await crud_users.get(db, id=user_id)`; `briefing = await load_todays_briefing(db, user,
   now)`. If there is one, add the system message from `format_briefing_for_chat` after the goals
   block.
3. **Unanswered briefing:** add one more system message (draft):
   > Today's briefing is still waiting for the user's choice. If the user's latest message picks one
   > of its directions (by number, by label, or clearly by meaning), set briefing_pick to
   > {kind: "option", option_id: that direction's id}. If it clearly states their own plan for the
   > day instead, set {kind: "own_plan"}. Otherwise leave briefing_pick empty. If they did pick,
   > make your reply one short, focused next step for that choice, using exact calendar times where
   > useful.

   Then `run_with_validation_retry(tier="medium", response_format=CONVERSATION_REPLY_RESPONSE_FORMAT,
   validate=ConversationReplyDraft.model_validate_json)`. A pick whose `option_id` isn't in the
   briefing's options is dropped (`briefing_pick=None`), so the reply still goes out.
4. **Otherwise** (no briefing, or already answered): the plain `complete()` call, exactly as now.
5. `SYSTEM_PROMPT` gains: "If a morning briefing is shown below, you can refer to it."

No extra LLM call in either case (decided). The module docstring says the future in-app send
endpoint reuses this plus `apply_typed_pick`.

---

## 12. Worker — `core/worker.py`
```
from .briefing.jobs import (BRIEFING_FOLLOW_UP_MAX_TRIES, BRIEFING_JOB_TIMEOUT_SECONDS, BRIEFING_MAX_TRIES,
                            enqueue_due_briefings, run_morning_briefing, send_briefing_follow_up)

functions += [
    # Raised timeout: the just-in-time Notion re-check has no limit of its own (decided
    # 2026-10-07), so the whole job gets the same 30 min as onboarding.
    func(run_morning_briefing, max_tries=BRIEFING_MAX_TRIES, timeout=BRIEFING_JOB_TIMEOUT_SECONDS),
    func(send_briefing_follow_up, max_tries=BRIEFING_FOLLOW_UP_MAX_TRIES),
]
cron_jobs += [cron(enqueue_due_briefings, minute=set(range(0, 60, 5)))]   # every 5 min
```
The `reconcile_notion_pages` cron comment changes from "temporary substitute" to "daily safety net
for users with the briefing off". The in-progress timeout is unchanged (it's already
1800 + 10 because of `run_notion_initial_extraction`).

---

## 13. OpenAPI regeneration
After the backend is done: start the API, run `pnpm gen:api` in `web/` (it fetches
`/openapi.json` and regenerates `src/lib/api/schema.d.ts`), commit both files, and run `pnpm
typecheck`. No frontend code uses the new routes yet. The only existing shape that changes is
`UserCreate.timezone` (still a string, now validated), so typecheck should be clean. If the API
can't be started in the build session, export `app.openapi()` to `web/openapi.json` with a short
script and run `pnpm gen:api:offline`, as F1.4 did.

---

## 14. Tests

Style as before: `@pytest.mark.asyncio`, `mock_db`, `AsyncMock`, patch by module path, classes
named `TestXxx`. New files unless marked "extend".

### 14.1 `tests/test_briefing_schedule.py` — proves (a), (b), (c)
- **`TestIsBriefingDue`** (parametrized, fixed `now` values): before the time → no; at/after →
  yes; already sent since local midnight → no; sent yesterday → yes; turned off → no.
- **(b) catch-up:** time 07:00, now 15:05 local, nothing sent today → due. Same user at 00:05 the
  next day → **not** due (no next-day catch-up).
- **(c) DST, `America/New_York`:** 2026-03-08 time 02:30, now 03:00 local → due (the missing hour
  isn't skipped). 2026-11-01 time 01:30: due at the first 01:30 (fold 0); after "sending" then, the
  second 01:30 (fold 1) → not due. `local_day_start_utc` on both days matches the venv values in
  §0.
- **(c) time zone change:** sent 07:00 Africa/Lagos; zone switched to America/New_York the same
  day → not due again. The Honolulu example from Q6 → due on the new local day.
- **`TestUserZone`**: a bad stored zone → UTC + a warning; never raises.
- **`TestNextBriefingAt`**: today vs tomorrow, off → `None`, DST day.
- **`TestBriefingJobId`**: includes user, date and HHMM.

### 14.2 `tests/test_briefing_jobs.py` — proves (a), (b), (d), (e), (f), (i)
- **`TestEnqueueDueBriefings`**: enqueues only due users with the deterministic `_job_id`; one bad
  user row doesn't stop the loop; **(a) never twice:** a second tick with the same state calls
  `enqueue_job` with the **same** `_job_id` (ARQ makes that a no-op), and after the job has set
  `last_briefing_sent_at` the user isn't enqueued at all.
- **`TestRunMorningBriefing`**:
  - not due anymore (off / time moved later / sent) → returns before Notion and the LLM.
  - zone changed since enqueue (local date differs) → returns.
  - **(d)** `reconcile_notion_for_user` raises → logged, the briefing is still saved and sent.
  - Notion runs on `job_try == 1` only; on `job_try == 2` it isn't called.
  - LLM raises → `arq.Retry`, nothing saved.
  - **(i)** empty day → no LLM call, fixed text, no options, `quiet_day=True`.
  - **(f) Telegram switch:** linked + on → `send_telegram_message` enqueued with text + keyboard
    (`brf:<id>:1` …); linked + off → not enqueued, feed row still saved; not linked → not enqueued.
  - Feed row saved **before** the Telegram enqueue (call order asserted).
- **`TestSaveBriefing`** — **(a) two workers:** compile the statement and assert `FOR UPDATE`; when
  the locked row already shows a send today → rollback, no insert, returns `None`.
- **`TestSendBriefingFollowUp`**: creates the follow-up row + mirrored `conversation_message` and
  sends on Telegram when the pick came from Telegram; in-app pick → no Telegram send; existing
  follow-up → no-op; LLM fails on try 1 → `Retry`; fails on the last try → the fixed text is saved
  and sent; unresolved briefing → no-op.
- **`TestWorkerRegistration`**: `run_morning_briefing` has `timeout == 1800` and `max_tries == 3`;
  `send_briefing_follow_up` has `max_tries == 3`; the cron runs on minutes 0, 5, …, 55.

### 14.3 `tests/test_briefing_inputs.py` — proves (e) and the bounds
- `_change_window_start`: first briefing → 24 h; normal → `last_briefing_sent_at`; 30 days ago →
  capped at 7 days.
- Change records: `conversation` excluded; summaries cut to 300 characters; the cap applied.
- **(e)** calendar: not connected → `not_connected`; `get_valid_access_token` or
  `calendar_list_events` raising → `failed`, no exception out; ok → events in local time, all-day
  events flagged, time window = local day start → next local day start.
- Open tasks: deleted tasks excluded, overdue first, no date last, cap + "not shown" count.
- Goal activity: counts per goal from the grouped query, "days since" uses the newest of task and
  goal times, paused/dropped goals absent (the loader).
- Ends with `db.commit()` before returning.

### 14.4 `tests/test_llm_briefing.py`
- Tier `"high"`; `BriefingDraft` schema has `minItems: 2` / `maxItems: 3` on directions.
- `format_briefing_prompt`: sections present, "couldn't be read today" when failed, "not
  connected" when missing, "…and N more", local times.
- `compose_briefing`: option ids `"1".."3"` in order, `content` layout, empty-day text.

### 14.5 `tests/test_feed_resolution.py` + `tests/test_briefing_picks.py` — proves (g)
- `resolve_feed_message`: the compiled statement has `resolved_at IS NULL` and `user_id` in the
  `WHERE` and `RETURNING id`; returns False when no row comes back.
- `record_briefing_pick`: accepted → follow-up enqueued once with its `_job_id`; already answered →
  no enqueue; bad option → `invalid_option`; yesterday's → `not_today`.
- `apply_typed_pick`: an option pick stores `resolved_option_id` + the user's words; own plan
  stores only the words; the follow-up row = the reply text; nothing is enqueued.
- `parse_briefing_callback`: good, wrong prefix, bad uuid, missing option.

### 14.6 `tests/test_feed.py` — proves (h)
- **`TestReadFeed`**: `get_multi_by_cursor` called with `sort_column="seq"`, `sort_order="desc"`,
  `cursor=before`, `user_id`; `next_before` = FastCRUD's `next_cursor`; `before=0` → 422; ETag 304
  on a repeat. **(h) stable paging:** two pages from a fixed set of rows (mocked), with a new row
  added between the calls → page 2 is exactly the rows below page 1's last `seq`, nothing repeated
  or skipped.
- **(h) answered after a pick:** the row returned after a pick has `resolved_at` and
  `resolved_option_id` set.
- **`TestWriteFeedResponse`**: option → 200 `accepted=True`; second pick → 200 `accepted=False`,
  row unchanged; both `option_id` and `text` (or neither) → 422; non-briefing → 400; bad option →
  400; old briefing → 400; another user's → 403; missing → 404.

### 14.7 `tests/test_briefing_routes.py` — proves (f)
- `GET /briefing/today`: none yet → `briefing: null` + `next_briefing_at`; exists → the row.
- `GET /briefing/settings`: values from the user + `next_briefing_at`.
- `PATCH /briefing/settings`: each field alone; **(f)** `briefing_enabled=false` → `next_briefing_at`
  null; `briefing_telegram_enabled` flips; `timezone="Mars/Base"` → 422; `"utc"` → 422 (exact
  spelling); explicit `null` → 422; seconds stripped from `briefing_time`; empty body → no update.
- `tests/test_users.py` (extend): register with a bad time zone → 422; default `"UTC"` still works.

### 14.8 `tests/test_llm_conversation.py` (extend) — proves (g) typed
- No briefing today → plain `complete()` (no `response_format`), `briefing_pick=None`.
- Unanswered briefing → its system message is present, the call uses the structured format, and a
  returned option pick comes back on `ConversationReply`.
- Returned `option_id="7"` (not shown) → `briefing_pick=None`, reply text still returned.
- Answered briefing → system message says what was picked, plain call.

### 14.9 `tests/test_telegram_jobs.py` (extend) — proves (g) tap + typed
- Callback `brf:<id>:2` → pick recorded on channel `telegram`, follow-up enqueued, toast "Picked: …";
  second tap → toast "You already picked: …", no enqueue; other user's / missing row → toast, no
  pick; malformed → answered, nothing else.
- `notion_goal:` callbacks behave exactly as before (existing tests pass; one asserts the answer is
  still sent).
- Message with a pick in the reply → `apply_typed_pick` called; it raising doesn't stop the reply
  being stored and sent; a pending Notion clarification still wins (Q8.4).

### 14.10 `tests/test_notion_jobs.py` (extend) — proves (d)
- `reconcile_notion_pages` skips a connection whose user has the briefing on and still reconciles
  one whose user has it off.
- `reconcile_notion_for_user`: no connection → `False`, no calls; with one → calls
  `reconcile_notion_connection`.

### 14.11 `tests/test_goal_context.py` (extend)
`load_open_goals` rows now include `created_at` / `updated_at`; the filters are unchanged.

---

## 15. Verification

Run from `backend/` unless noted.

### 15.1 Migration on the real local Postgres (ports 5434/6380 via the gitignored override)
1. `docker compose up -d db redis`
2. `uv run alembic upgrade head` → `f3c8a1d6b2e4` on top of `e5d1a8c3b947`.
3. `\d users`: the four new columns with their defaults (`true`, `'07:00:00'`, `true`, nullable
   `timestamptz`). `\d feed_message`: every column in §3.1, `seq bigint generated always as
   identity`, `uq_feed_message_seq`, the three indexes (one partial, `WHERE type = 'briefing'`),
   both FKs with their `ON DELETE` rules.
4. `uv run alembic downgrade -1` → table and columns gone → `uv run alembic upgrade head` again.

### 15.2 Live smoke test (a throwaway script in the scratchpad, not committed)
- **D-05 first:** before the model fix, update `integration_connection.token_expires_at` and
  `telegram_link.last_failure_at` with `datetime.now(UTC)` through FastCRUD → expect the asyncpg
  `DataError`. After the fix, the same writes succeed and read back time-zone-aware.
- Insert three feed rows through `crud_feed_messages.create(... schema_to_select=FeedMessageRead)`:
  `seq` comes back filled and increasing; a `BriefingPayload` with datetimes saves (the JSON-mode
  serializer works).
- An explicit `seq` value in a raw insert is refused (`GENERATED ALWAYS`).
- `get_multi_by_cursor(sort_column="seq", sort_order="desc", limit=2)` then with
  `cursor=next_cursor` → no overlap, newest first.
- **Atomic resolve:** two sessions run `resolve_feed_message` on the same row at once
  (`asyncio.gather`) → exactly one returns True; the row holds that one's option.
- **Two-worker guard:** two sessions run `_save_briefing` for the same user at once → one inserts,
  the other waits on the lock, sees the send and returns `None`; one briefing row,
  `last_briefing_sent_at` set once.
- Partial index used: `EXPLAIN` of the "today's briefing" query shows
  `ix_feed_message_user_id_briefing_date`.
- Clean up.

### 15.3 Automated checks
- `uv run pytest`: everything passes (515 existing plus the new ones).
- `uv run ruff check` and `uv run ruff format --check` (on files 1.10 touches only, the 1.9 rule).
- `uv run mypy src`: **no new errors** over the 13-error D-07 baseline.
- `web/`: `pnpm typecheck` after `pnpm gen:api`.

### 15.4 App + worker walkthrough (no real LLM, Google or Telegram — see 15.6)
1. `uv run uvicorn …` and the ARQ worker. Register → login.
2. `GET /briefing/settings` → defaults, `next_briefing_at` set. `PATCH` time to 2 minutes from now
   (local), zone `Africa/Lagos`; a bad zone → 422.
3. **Quiet empty day (no LLM needed):** the new user has nothing → within 5 minutes the worker log
   shows `enqueue_due_briefings` → `run_morning_briefing`; `GET /briefing/today` has the fixed
   text, no options; `GET /feed` lists it; `users.last_briefing_sent_at` set. **(i), (a), (b)
   live.**
4. Restart the worker → no second briefing (the guard). Move the time 10 minutes later → still none
   today. **(a) live.**
5. **With directions:** in psql, add an open task, set `last_briefing_sent_at` to yesterday. Without
   an LLM key the job fails, retries (log shows `↻`), then fails. That's expected (N-12) and proves
   the retry path. Then run `run_morning_briefing` once from a scratchpad script with
   `call_briefing_llm` patched to return a fake draft (no test-only hook is added to the app). The
   saved row has 3 options.
6. `POST /feed/{id}/response {"option_id": "2"}` → 200 `accepted: true`; again → `accepted:
   false`; `GET /feed` shows it answered; the follow-up job ran (fixed reply, since there's no LLM
   key) → a follow-up row with `reply_to_id`. **(g), (h) live.**
7. `/openapi.json` lists the five new routes.

### 15.5 What proves each required behaviour
| Required | Proven by |
|---|---|
| (a) enqueued once local time passes, never twice a day, incl. two workers | §14.1, §14.2 `TestEnqueueDueBriefings` / `TestSaveBriefing`, §15.2 two-worker guard, §15.4 steps 3–4 |
| (b) missed briefing catches up the same day, not the next | §14.1 catch-up cases, §15.4 step 3 |
| (c) DST / time-zone edge cases | §14.1 DST + zone-change cases |
| (d) Notion errors don't block; the daily cron skips briefing users | §14.2 (Notion raises), §14.10 |
| (e) Google Calendar failure still sends | §14.3 calendar cases, §14.2 |
| (f) Telegram switch and on/off switch | §14.2 Telegram cases, §14.7 |
| (g) tap and typed picks saved once + follow-up; resolved can't be re-picked | §14.5, §14.6, §14.8, §14.9, §15.2 atomic resolve, §15.4 step 6 |
| (h) feed history paginates stably, shows the briefing answered after a pick | §14.6, §15.2 cursor check, §15.4 step 6 |
| (i) quiet days get a short briefing | §14.2 empty day, §14.4, §15.4 step 3 |

### 15.6 Still not verified live
No real LLM key (**N-12**): the real briefing text and directions, the typed-pick detection, the
follow-up wording, and whether the structured chat output works on the `medium` provider. No real
Google client (**N-14/N-16**): the live calendar read and token refresh. No real Telegram bot
(**N-22**): the briefing message with buttons, taps, toasts. The live smoke test covers the database
side of each.

### 15.7 After the build
- `project-manager/erd.md`: `USERS` gains `briefing_enabled`, `briefing_telegram_enabled` (and
  `briefing_time` / `last_briefing_sent_at` move from "planned" to built); new `FEED_MESSAGE`
  entity (with `seq`, the resolution fields, `reply_to_id` self-link) and `USERS ||--o{
  FEED_MESSAGE`.
- `phase-tracker.md`, `session-notes.md`, `decisions-log.md` (confirm the proposed rows),
  `open-items.md` (close B-10; update B-04: parts 2 and 4 done; close D-05 if fixed; N-34: briefing
  settings done).
- Commit on `feature/1.10-morning-briefing` only after Tola reviews.

---

## 16. Not built in 1.10 (reminder)
- The POST-a-chat-message endpoint and the SSE stream (rest of B-04).
- Writing ordinary chat text into the feed (Q8.12, N-51).
- The briefing's "open question", or any interrupt machinery (1.11).
- Per-type notification switches and channel-health warnings (1.13).
- Any change to tasks or goals when a direction is picked.
- Removing Telegram buttons after a tap (Q11.2).
- Feed retention / deletion (Q11.8, with N-34's privacy work).
- Learning from picks (Phase 3) — they're only stored.
- Frontend screens (F1.2, F1.7) — only their API.
- Moving the "is due" check into SQL (fine at Phase 1 size).
- Changing the Notion-clarification-first order for typed messages (Q8.4, N-49).
