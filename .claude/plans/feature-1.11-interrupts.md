# Feature 1.11 — Interrupts: implementation plan

Branch: `feature/1.11-interrupts`, from `e97b003` (Feature 1.10). Alembic tip: `f3c8a1d6b2e4`.
Scope: the 20-question grill round with Tola on 2026-10-14 (all logged in
`project-manager/decisions-log.md`, 2026-10-14 rows). This plan does **not** reopen those. Where I
had to make a design call the grill didn't cover, it's marked **[proposed]** and collected in §1
so Tola can flip it before the build.

---

## 0. What 1.11 does, in one page

An **interrupt** is the assistant asking you ONE question with 2–3 buttons plus free text. It's
saved in the in-app feed (built in 1.10) and, if you allow it, also sent to Telegram.

| Kind | When | Buttons | What an answer does |
|---|---|---|---|
| **Unsure task/goal** (`candidate_confirm`) | In a batch at your briefing time, max 5/day, even if the briefing is off | [Add it] [Not a task] | Add: create it as found. Not a task: drop it and don't ask about similar ones for 60 days. Typed: small corrections ("yes, but Monday") |
| **Briefing question** (`briefing_question`) | At the end of the briefing, only when the AI is unsure | 2–3 written by the AI | Saved + one short reply. Nothing else changes |
| **Deadline nudge** (`deadline_nudge`) | 2 h before a task's due time; at 15:00 for open tasks due today with no time | [Done already] [Move to tomorrow] [I'm on it] | Done: mark done. Move: +1 day. On it: nothing, no more nudges today. Typed: small changes ("Monday 10am") |

Also:
- **"I added X" notices** (`task_confirmation`): when the AI is SURE and creates a task/goal, an
  in-app line with [Undo]. Never on Telegram, never capped. Bulk runs (onboarding, a new Notion
  page) post one summary line instead.
- **Tasks get an optional due time** — model, API, AI extraction, Notion, and the Tasks page.
- **Typed answers**: the existing chat AI call decides which open question (if any) a message
  answers. Telegram "Reply" pins it. **Notion's question stops grabbing typed messages** (N-49).
- **Flood control**: real-time interrupts (briefing question + deadline nudges) max 5/day,
  deadline nudges max 2/day, nothing new during quiet hours (21:00–07:00 local, a user setting).
- **Expiry**: unsure task/goal 3 days, briefing question end of day, deadline nudge at the
  deadline. Expired = "no decision".
- **Per-user daily LLM token cap** on every AI call, with "pause and catch up" when it's hit.

**AI logging services (global rule):**
1. Decision log — **not built** (Tola's call; debt D-09).
2. Redaction audit — **not applicable** (MyPA never hides personal details by design).
3. Personal-data access audit — **not applicable** (one account = one person, own data, with consent).
4. LLM budget — **built here** (§7.9).

**Added after the agent-architecture review (2026-10-14):** the AI's reply text never states an
outcome — code appends the real one (§7.12), and every AI call emits one structured event with
OpenTelemetry GenAI field names (§7.13).

---

## 1. Design calls the grill didn't cover — [proposed], easy to flip

**P1. A queue table for unsure candidates (`item_candidate`).** Today unsure candidates only
live inside each memory record's `tasks`/`goals` JSON. Batching, "don't ask again for 60 days"
and "drop after 7 days unasked" all need a real row with a status. So the extraction pipeline
also writes one `item_candidate` row per below-threshold candidate, in the same transaction.
*Alternative:* scan the JSON of recent memory records each morning — no table, but no status, so
it would ask the same thing every day.

**P2. Notion's unsure items stay out of the batch.** Notion's below-threshold items are dropped
in `core/notion/persistence.py::_create_item` and have a block link to manage. Tola kept the
Notion flow as it is (2026-10-14), so only conversation/email/calendar tasks and
conversation/email goals feed the queue. *Flip:* add Notion candidates later with the link logic.

**P3. "Not a task" blocks asking AND auto-creating.** Q5 said "similar candidates are not asked
again for 60 days". I propose a rejected candidate also joins the dedup pool for confident
auto-creation, so a later confident mention of the same thing isn't silently created after you
said "not a task". *Flip:* block asking only.

**P4. The briefing-time batch and the briefing question ignore quiet hours.** You chose the
briefing time yourself, so everything that rides on it (briefing, its question, the batch) goes
out at that time even if it falls inside quiet hours (e.g. briefing 06:30, quiet until 07:00).
Quiet hours apply to deadline nudges, which are the only thing that fires at a time the app picks.
*Flip:* hold the batch/question until quiet hours end.

**P5. Which answers get an AI reply.** Only the **briefing question** gets a short AI reply
(Q13). Candidate and nudge answers get **fixed text** ("Added ✓ 'Renew domain'", "Moved to
tomorrow"). Typed corrections use one small `medium` call to read the correction, then fixed
text. Keeps cost and failure points down.

**P6. Expiry is checked on read, no expiry cron.** Each interrupt row gets `expires_at`.
"Expired" = unanswered and `expires_at` has passed. The answer write refuses expired rows
(`resolve_feed_message` gains `expires_at IS NULL OR expires_at > now`). The API returns an
`expired` flag; Telegram taps on an expired one get a toast. Unasked candidates older than 7 days
are marked `expired` by the batch job itself.

**P7. Settings route.** New `GET/PATCH /interrupts/settings` for `quiet_hours_start`,
`quiet_hours_end`, `interrupts_telegram_enabled` (mirrors `/briefing/settings`; F1.7 shows both).
1.13 may later merge them into one notifications route.

**P8. Budget numbers.** `LLM_DAILY_TOKEN_CAP_PER_USER = 300_000` and
`LLM_BRIEFING_TOKEN_RESERVE = 40_000` (other calls stop at cap − reserve; the briefing may use the
reserve). These are guesses until a real key gives real usage (N-12) — config only.

**P9. Budget class passed by the caller.** `complete()`/`run_with_validation_retry()` take a
`BudgetContext(user_id, timezone, kind, feature)` where `kind` is `interactive` | `background` |
`briefing` and `feature` names the caller (`extraction`, `chat_reply`, `briefing`, … — used by the
§7.13 events). A missing context is a programming error (asserted), so no AI call can skip the cap.

**P10. Undo has no time limit.** The notice's [Undo] works until you use it (or the item was
already deleted). Undo = the same soft delete as `DELETE /tasks/{id}` / `/goals/{id}`, so the
1.8/1.9 dedup pool already blocks similar items for 60 days.

**P11. Bulk-summary [Review] link.** The summary row's payload carries `source` and a
`created_from`/`created_to` window plus counts. The chat screen (F1.2, later) turns that into a
Tasks/Goals page link; this plan adds `created_from`/`created_to` filters to `GET /tasks` and
`GET /goals` so the link has something to point at.

---

## 2. Build order

1. Migration + models (§3), config (§4), schemas (§5), CRUD (§6).
2. LLM budget (§7.9) + per-call AI events (§7.13) — both live in `LlmService` and touch every AI
   call, so do them first and keep the suite green.
3. Due time: model/API/extraction/Notion (§7.8) + Tasks page (§9).
4. Candidate queue writes in the extraction pipeline (§7.2).
5. Feed/interrupt core: create, deliver, answer, expiry (§7.1, §7.3).
6. Batch job (§7.4), briefing question (§7.5), deadline nudges (§7.6), notices (§7.7).
7. Typed-answer matching + Telegram Reply hint + N-49 fix (§7.10, §7.11), with the
   outcome-confirmation rule built in from the start (§7.12).
8. Routes (§8), worker (§10), OpenAPI regen + web (§9), tests (§11), live checks (§12).

---

## 3. Migration + models

### 3.1 New migration `<rev>_interrupts.py` (down_revision `f3c8a1d6b2e4`), hand-written

- `tasks.due_time` — `TIME`, nullable. A local wall-clock time in the user's `timezone` (same
  idea as `users.briefing_time`). Only meaningful with `due_date`.
- `users`:
  - `quiet_hours_start` `TIME NOT NULL DEFAULT '21:00'`
  - `quiet_hours_end` `TIME NOT NULL DEFAULT '07:00'`
  - `interrupts_telegram_enabled` `BOOLEAN NOT NULL DEFAULT true`
  - `last_candidate_batch_on` `DATE NULL` — the one-batch-per-local-day guard
- `feed_message`:
  - `expires_at` `TIMESTAMPTZ NULL`
  - `subject_id` `UUID NULL` — the task/goal/candidate a row is about (no FK: points at different
    tables, same pattern as `notion_block_link.item_id`)
  - `telegram_message_id` `BIGINT NULL` — set after the Telegram copy is sent (Reply hint)
  - Index `(user_id, subject_id)` partial `WHERE subject_id IS NOT NULL`
  - Index `(user_id, telegram_message_id)` partial `WHERE telegram_message_id IS NOT NULL`
  - Partial index for open interrupts: `(user_id, seq)` `WHERE type = 'interrupt' AND resolved_at IS NULL`
- New table `item_candidate`:
  `id` uuid7 PK, `user_id` FK users CASCADE, `item_type` (`task`|`goal`), `title` String(255),
  `candidate` JSONB (the `ExtractedTaskCandidate`/`ExtractedGoal` dump), `confidence` float,
  `source_type`, `memory_record_id` FK `memory_extraction_record` SET NULL,
  `status` (`pending`|`asked`|`added`|`rejected`|`expired`|`duplicate`) default `pending`,
  `feed_message_id` FK `feed_message` SET NULL (the question), `decided_at` TIMESTAMPTZ NULL,
  `created_at`/`updated_at`. Index `(user_id, status, created_at)`.
- `memory_extraction_record.source_type` is a plain `String(20)` — no DB change for the new
  `decision` value (schema Literal only).

Verify: `alembic upgrade head`, `\d` on all four tables, `downgrade -1` → `upgrade head`.

### 3.2 Models
- `models/task.py`: `due_time: Mapped[time | None]`.
- `models/user.py`: the four new columns (comment: quiet hours apply to deadline nudges only, P4).
- `models/feed_message.py`: three new columns + indexes; docstring updated (interrupt kinds,
  expiry rule, Reply hint).
- `models/item_candidate.py` (new), registered in `models/__init__.py`.
- Every datetime column explicit `DateTime(timezone=True)` (D-05 lesson).

---

## 4. Config — `core/config.py`

New `InterruptSettings` mixin (added to `Settings`):
```
INTERRUPT_REALTIME_DAILY_CAP = 5        # briefing question + deadline nudges
INTERRUPT_DEADLINE_DAILY_CAP = 2
INTERRUPT_CANDIDATE_BATCH_SIZE = 5
INTERRUPT_CANDIDATE_MAX_AGE_DAYS = 7     # unasked candidates expire
INTERRUPT_CANDIDATE_EXPIRY_DAYS = 3      # an asked candidate question
INTERRUPT_CANDIDATE_REJECT_BLOCK_DAYS = 60
INTERRUPT_DEADLINE_LEAD_MINUTES = 120
INTERRUPT_AFTERNOON_NUDGE_TIME = "15:00"
INTERRUPT_OPEN_QUESTIONS_FOR_CHAT = 5
```
New `LlmBudgetSettings`: `LLM_DAILY_TOKEN_CAP_PER_USER = 300_000`,
`LLM_BRIEFING_TOKEN_RESERVE = 40_000` (P8).

---

## 5. Schemas

- `schemas/feed_message.py`:
  - Payload union gains `InterruptPayload` (discriminated on `kind`:
    `candidate_confirm` {candidate_id, item_type, title, due_date, due_time, source_type, source_hint},
    `briefing_question` {briefing_id},
    `deadline_nudge` {task_id, due_date, due_time, nudge: `timed`|`afternoon`})
    and `NoticePayload` (`item_added` {item_type, item_id, title, source_type} |
    `bulk_summary` {source_type, task_count, goal_count, created_from, created_to}).
    `FeedMessageBase.payload` becomes `BriefingPayload | InterruptPayload | NoticePayload | None`
    with a `kind`/type discriminator; keep the JSON-mode dump (D-08).
  - `FeedMessageRead` gains `expires_at`, `subject_id` and a computed `expired: bool`.
  - Create-internal gains `expires_at`, `subject_id`.
- `schemas/item_candidate.py` (new): hierarchy per the global convention (Create/CreateInternal/
  Update/Read stubs; internal updates pass dicts).
- `schemas/task.py`: `due_time: time | None` on Base/Read/Create/Update; a validator: `due_time`
  needs `due_date` (422 otherwise; clearing `due_date` clears `due_time`).
- `schemas/memory_extraction_record.py`: `ExtractedTaskCandidate.due_time: time | None`;
  `source_type` Literal adds `decision`.
- `schemas/conversation_message.py`: `ConversationReplyDraft` generalises `briefing_pick` to
  `answer: {question_ref: int, kind: "option"|"text", option_id: str | None} | None` (the briefing
  pick becomes one case of it — see §7.10).
- `schemas/interrupt.py` (new): `InterruptSettingsRead/Update` (times validated; start ≠ end),
  the correction drafts for §7.3 (`CandidateCorrectionDraft`, `NudgeCorrectionDraft`).
- `schemas/briefing.py` / `core/llm/briefing.py` draft: optional
  `question: {text, options: list[2..3]}`.
- `schemas/telegram_webhook.py`: `TelegramMessage.message_id: int | None`,
  `reply_to_message: TelegramReplyRef | None` (`message_id` only).

---

## 6. CRUD
- `crud/crud_item_candidates.py` (new).
- No change to `crud_feed_messages` (raw `select`s for the count/open-question queries live in
  `core/interrupts/`).

---

## 7. Core logic — new package `core/interrupts/`

### 7.1 `core/interrupts/feed.py` — create + deliver
- `create_interrupt(db, user, *, kind, content, options, payload, subject_id, expires_at,
  reply_to_id=None, commit=True) -> dict` — one feed row (`type="interrupt"`).
- `deliver_to_telegram(db, redis, user, row)` — the ONE place `interrupts_telegram_enabled` is
  read (1.13 swaps it). Buttons `int:<uuid>:<option id>` (≤ 42 bytes). Enqueues
  `send_telegram_message(chat_id, text, keyboard, feed_message_id=row.id)`.
- `realtime_count_today(db, user, now)` / `deadline_count_today(...)` — counts today's (local day)
  interrupt rows by `payload->>'kind'`.
- `in_quiet_hours(user, now)` — handles windows that cross midnight.

### 7.2 Candidate queue writes — `core/llm/extraction.py`
In `run_memory_extraction_pipeline`, same transaction: every task candidate below
`CONFIDENCE_THRESHOLD` (any of conversation/email/calendar) and every goal candidate below it
(conversation/email only — `GOAL_SOURCE_TYPES`) becomes an `item_candidate` row (`pending`).
Calendar's `embed=False` path included. No dedup here — it runs at ask time (§7.4), against the
pool as it is then.

Rejected block (P3): `core/items/dedup.py::load_dedup_pool` also loads `item_candidate` rows with
`status='rejected'` and `decided_at` within `INTERRUPT_CANDIDATE_REJECT_BLOCK_DAYS` (title only,
treated as closed — never filled). Applies to both the confident path and the batch.

### 7.3 `core/interrupts/answers.py` — answering (tap, in-app, typed)
`answer_interrupt(db, redis, user, message, *, option_id, text, channel) -> AnswerOutcome`:
1. Valid option? Not expired? → `resolve_feed_message` (now also refuses expired rows, P6).
2. Dispatch on `payload.kind`:
   - `candidate_confirm`: option 1 → create the task/goal from `item_candidate.candidate` through
     the same create path as auto-creation (dedup re-checked; a duplicate found now → "You already
     have this" + status `duplicate`); `added`. Option 2 → `rejected`. Typed text →
     `core/llm/interrupt_correction.py::interpret_candidate_reply` (`medium`): returns
     add/reject + corrected fields (title, due_date, due_time, urgency) → apply.
     Memory record only for typed corrections (Q14).
   - `deadline_nudge`: option 1 → mark done via `core/tasks/updates.py::set_task_status` (extracted
     from `patch_task_status`, keeps the `sync_status_to_notion` enqueue); option 2 → due_date +1
     day via `core/tasks/updates.py::update_task_fields` (extracted from `patch_task`, keeps sticky
     handling); option 3 → nothing. Typed → `interpret_nudge_reply` (`medium`) → done / new
     due date/time / nothing. Memory record only for typed changes.
   - `briefing_question`: save; enqueue `send_interrupt_follow_up` (the 1.10 follow-up job shape:
     `medium`, 3 tries, then fixed text); memory record (Q14).
3. Fixed-text replies (P5) saved as `type="text"` feed rows threaded by `reply_to_id`, copied to
   `conversation_message`, sent back on the channel the answer came from.

Memory record for a "meaningful" answer: `source_type="decision"`, summary built in code (no LLM):
`"{date}: asked '{question}'. User answered: '{answer}'."`, embedded with `embed_text`. One
helper `record_decision_memory(...)`.

### 7.4 `core/interrupts/batch.py` — the unsure-candidate batch
Job `send_candidate_batch(ctx, user_id, local_date)`:
1. Guard: lock the user row, skip if `last_candidate_batch_on == local_date`.
2. Mark `pending` older than 7 days `expired`.
3. Load `pending` (oldest first, then higher confidence); dedup each against the current pool
   (+ rejected candidates) and against each other → mark `duplicate`.
4. Take up to 5 → one `candidate_confirm` interrupt each (expires +3 days), mark `asked`,
   set `last_candidate_batch_on`, commit, then Telegram. Not counted in the real-time cap.

Triggering:
- Briefing on: `run_morning_briefing` enqueues it right after the briefing is saved (and after the
  briefing question, §7.5), so the order is briefing → question → batch.
- Briefing off: `enqueue_due_briefings` also selects users with the briefing off who have pending
  candidates and whose local time ≥ `briefing_time` and `last_candidate_batch_on < today` →
  enqueue with `_job_id=f"candidates:{user}:{date}"`.
- Expired asked candidates: the batch also marks `asked` candidates whose question expired as
  `expired` (they may be asked again if they reappear — Q7).

### 7.5 Briefing question — `core/llm/briefing.py`, `core/briefing/jobs.py`
- Prompt: "If, and only if, you're genuinely unsure which of two things matters more today, add
  ONE question with 2–3 short options." Draft field `question` optional.
- `compose_briefing` unchanged for the briefing row; after `_save_briefing`, if `draft.question`
  and `realtime_count_today < cap`: `create_interrupt(kind="briefing_question", reply_to_id=briefing
  row, expires_at=end of local day)`, then Telegram (the briefing's own switch governs the
  briefing; the question follows `interrupts_telegram_enabled`).
- Empty-day briefings (no LLM call) never have a question.

### 7.6 `core/interrupts/deadlines.py` — deadline nudges
Cron `enqueue_deadline_nudges` every 5 min (same pattern as briefings): users with open,
non-deleted tasks due today (local) → `send_deadline_nudges(ctx, user_id, local_date)` with
`_job_id=f"nudges:{user}:{date}:{HHMM}"` rounded to the tick.

The job (under the user-row lock):
- Skip if `in_quiet_hours`, or caps reached.
- Timed tasks: `now ≥ due_at − 120 min` and `now < due_at`.
- Date-only tasks due today: `now ≥ 15:00` local.
- Skip tasks with any `deadline_nudge` row today (`subject_id`), answered or not — covers
  "I'm on it" and "already nudged".
- Order: timed first by due_at, then urgency high→low. Create up to the remaining caps.
  `expires_at` = due_at (timed) or end of local day.
- A nudge that would only become allowed after its deadline (quiet hours) is never created.

### 7.7 `core/interrupts/notices.py` — "I added X" + Undo
- `post_item_added_notice(db, user_id, item_type, item, source_type, commit=False)` — `type=
  "task_confirmation"`, options `[{"id": "1", "label": "Undo"}]`, `subject_id=item.id`, in-app only.
- Called from `run_memory_extraction_pipeline` (each confident create, same transaction) and from
  `core/notion/persistence.py::_create_item` (edit path), **unless** the caller passes
  `notify=False`.
- Bulk: `run_onboarding_ingestion` and `run_notion_initial_extraction` pass `notify=False` and
  post one `bulk_summary` notice at the end (counts from rows created in the run window). No
  notice when nothing was created.
- Undo (`answer_task_confirmation`): soft delete via `core/tasks/updates.py::soft_delete_task`
  / the goals twin (extracted from the DELETE routes); reply "Removed 'X'." Already deleted →
  `accepted:false` toast. Bulk summary has no buttons.

### 7.8 Due time
- API: create/patch/read carry `due_time`; `GET /tasks` sorts `due_date, due_time NULLS LAST`.
  New `created_from`/`created_to` filters on `GET /tasks` and `GET /goals` (P11).
- Extraction prompt (`core/llm/extraction.py`): "If a specific time is stated ('by 3pm', 'before
  the 10am call'), set due_time in the user's local time; otherwise leave it empty." The prompt
  gets the user's time zone name.
- Dedup: `due_time` added to the task spec's `fillable_fields` (filled only with `due_date`).
- Notion: `NotionPersistenceAction.due_time`, classification/initial-extraction schemas and
  prompts, `_create_item`/`_update_item` (not sticky — same as `due_date`).
- Briefing inputs: open-task lines show the time when set (small `core/briefing/inputs.py` change).

### 7.9 `core/llm/budget.py` — per-user daily token cap
- `BudgetContext(user_id, timezone, kind)`; `LlmBudgetExceeded(resume_at: datetime)`.
- Key `llm_tokens:{user_id}:{local_date}` in Redis (the `cache` client); `INCRBY` prompt +
  completion tokens after each call, `EXPIRE` 48 h.
- `check(ctx)`: `used ≥ cap − reserve` blocks `interactive`/`background`; `used ≥ cap` blocks
  `briefing`. `resume_at` = the user's next local midnight.
- `LlmService.complete(..., budget: BudgetContext)` checks before and records after;
  `run_with_validation_retry(..., budget=...)` passes it through (each retry counts).
- Every `call_*` function gains a `budget` parameter; callers build it from the user row.

What each caller does on `LlmBudgetExceeded` ("pause and catch up"):

| Caller | kind | On cap |
|---|---|---|
| `generate_conversation_reply` (Telegram) | interactive | Fixed reply: "I've reached today's thinking limit — I'll be fully back after midnight." Message still stored |
| Telegram-message extraction (inside `process_telegram_message`) | background | Enqueue new job `extract_conversation_message(user_id, conversation_message_id)` with `_defer_until=resume_at` |
| `process_gmail_notification`, `process_calendar_webhook` | background | Re-enqueue itself with `_defer_until=resume_at` and a fresh `_job_id` suffix (`:resume`), return normally (a `Retry` would burn `max_tries`) |
| `run_onboarding_ingestion` | background | Same re-enqueue; status stays `pending` (shown as "still reading") |
| Notion edit/initial/clarification jobs | background | Same re-enqueue |
| `guess_task_fields`, `guess_goal_horizon` | background | Same re-enqueue |
| `run_morning_briefing` | briefing | Uses the reserve; if even that's gone, send the empty-day text (no LLM) |
| Briefing / interrupt follow-ups, corrections | interactive | Fixed text |
| `POST /memory/ingest` | interactive | `RateLimitException` (429) |

The 1.10 follow-up's fixed text and the 1.11 fixed texts already exist, so "fixed reply" is
always available.

### 7.10 Typed answers — `core/llm/conversation.py`
- Load open questions: today's unanswered briefing (as now), up to 5 newest unexpired unanswered
  interrupts, and the pending Notion clarification (if any). Number them 1..N in a system
  message with their options.
- If a Telegram Reply pointed at a feed row (`telegram_message_id`) → say "The user is replying
  directly to question K" (K = that row; if it's answered/expired, say so and don't match).
- When N ≥ 1 the call uses the structured format `{reply, answer: {question_ref, kind,
  option_id}}`; otherwise plain completion (unchanged).
- Code validates `question_ref` and `option_id` (shown ones only). Returns
  `ConversationReply(text, matched_question, answer)`.
- `process_telegram_message` dispatches: briefing → `apply_typed_pick` (1.10, unchanged);
  interrupt → `answer_interrupt(..., text=user_text)`; Notion clarification →
  `_resolve_pending_clarification` (1.7, unchanged).

### 7.11 Telegram changes
- **N-49 fix:** remove the early "pending clarification grabs the message" return in
  `process_telegram_message`; the pending clarification is now one of the open questions (§7.10).
  The `notion_goal:` callback path and the clarification itself stay as they are (Tola's call).
- Webhook: pass `reply_to_message.message_id` into `process_telegram_message`.
- `telegram_send_message` returns the sent `message_id`; `send_telegram_message` gains
  `feed_message_id: str | None` and writes `telegram_message_id` on that row after sending.
- `process_telegram_callback`: new `int:` prefix → `answer_interrupt` with a toast
  (accepted / already answered / expired / gone).

### 7.12 Verification — the AI's words never state an outcome
Found in the agent-architecture review: the chat reply is written by the AI **before** (and
without knowing) what the code does, so it can claim things that didn't happen — today ("I'll
remind you!" — MyPA has no reminders; extraction may have queued, skipped or created the task)
and more often with 1.11's typed answers (expired, already answered by a tap, invalid option,
duplicate at ask time, correction read differently).

Rule: **outcomes are always confirmed by code, after the write; the AI's text only talks.**
- `core/llm/conversation.py` `SYSTEM_PROMPT` gains: "You can't create tasks or goals, set
  reminders, or change anything yourself, and you don't know what the app did with this message.
  Never say you added, scheduled, changed or will remind about something."
- When the structured call matches an open question, its instructions say: "Reply naturally but
  don't confirm what happens — the app adds the confirmation." Code then appends the real
  outcome line from `answer_interrupt` / `apply_typed_pick` / the Notion resolution, e.g.
  "✓ Added 'Renew domain', due Mon 20 Oct." / "That question has expired — nothing changed." /
  "You'd already answered that one." One helper `outcome_line(outcome, …)` in
  `core/interrupts/answers.py`.
- The 1.10 typed-pick race ("reply may refer to a different choice") is closed the same way:
  on `already_answered`, the appended line names the stored choice.
- Telegram and in-app get the same combined text; the feed row stores it.
No extra AI call.

### 7.13 Per-call AI events — `core/llm/service.py`
After the budget check, `LlmService.complete()` emits one structlog event `gen_ai.call` per call
(success, failure, or blocked by the cap), using OpenTelemetry GenAI semantic-convention names so
a collector can take them later without renaming:
`gen_ai.operation.name="chat"`, `gen_ai.provider.name`, `gen_ai.request.model`,
`gen_ai.usage.input_tokens`, `gen_ai.usage.output_tokens`, plus `mypa.tier`, `mypa.feature`
(from `BudgetContext.feature`), `mypa.user_id`, `mypa.budget_kind`, `duration_ms`,
`mypa.outcome` (`ok` | `error` | `budget_blocked`), `mypa.validation_attempt` (set by
`run_with_validation_retry`). **Never** message content (same rule as the decision log). Logs
only — no table; the full decision log stays D-09.

---

## 8. Routes

- `api/v1/feed.py::write_feed_response`: dispatch on `type` — `briefing` (1.10, unchanged),
  `interrupt` → `answer_interrupt`, `task_confirmation` → undo. Errors: invalid option / expired →
  400 with a clear message; already answered → 200 `accepted:false` (as 1.10).
- `api/v1/interrupts.py` (new, `prefix="/interrupts"`, `tags=["interrupts"]`):
  `GET /interrupts/settings` (200) and `PATCH /interrupts/settings` (200).
- `api/v1/tasks.py`: `due_time` everywhere; `created_from`/`created_to`; handlers call the
  extracted `core/tasks/updates.py` functions (same behaviour, now shared with nudges).
- `api/v1/goals.py`: `created_from`/`created_to`; delete via the extracted helper.
- `api/v1/memory.py`: 429 on budget.

---

## 9. Frontend (the Tasks page, F1.5) + API types

- `pnpm gen:api` → `web/openapi.json` + `schema.d.ts`.
- `lib/tasks/form-schema.ts`: optional `due_time` ("HH:MM"), only enabled when a date is set;
  clearing the date clears the time.
- `components/tasks/task-fields.tsx`: native `<input type="time">` next to the date (design-system
  input sizes); `task-meta.tsx`/`task-row.tsx`: show "Fri 17:00".
- `lib/tasks/due-groups.ts`: within a day, timed tasks first by time.
- `components/tasks/task-calendar.tsx`: timed tasks as timed events (no end → 30 min), date-only
  stay all-day.
- `lib/tasks/queries.ts`: send/receive `due_time`; optimistic updates include it.
- Tests: form schema, row formatting, calendar mapping, due groups. Slow-3G/offline check as every
  feature (decisions 2026-09-25).
- Chat screen (F1.2) rendering of interrupts/notices is **not** in 1.11 — the feed shape here is
  its contract.

---

## 10. Worker — `core/worker.py`
- New functions: `send_candidate_batch` (max_tries 3), `send_deadline_nudges` (max_tries 3),
  `send_interrupt_follow_up` (max_tries 3), `extract_conversation_message` (max_tries 5).
- New cron: `enqueue_deadline_nudges` every 5 min (`unique=True`).
- `enqueue_due_briefings` also enqueues batches for briefing-off users (§7.4).

---

## 11. Tests (pytest classes, mocked DB/Redis/LLM/Telegram per `tests/conftest.py`)

- Migration/model: new columns' defaults; `item_candidate` statuses.
- Budget: under cap passes and records usage; at cap−reserve blocks background/interactive but not
  briefing; at cap blocks briefing; resets at the user's local midnight; validation retries count;
  every `call_*` passes a context (a test that `complete()` without one fails).
- Budget callers: Gmail/Calendar/Notion/onboarding/guess jobs re-enqueue deferred (not `Retry`);
  Telegram reply → fixed text, extraction deferred; briefing uses reserve then empty-day text;
  `/memory/ingest` 429.
- Candidate queue: below-threshold rows written in the same transaction (rollback test); calendar
  goals not queued.
- Batch: once per local day (two workers); 7-day expiry; dedup against existing items, rejected
  candidates, and each other; max 5; order; runs with the briefing off; order briefing →
  question → batch.
- Answers: add / reject / typed correction / duplicate-at-ask-time; reject blocks future asking and
  confident auto-create for 60 days (P3); expired refused (route 400, Telegram toast); already
  answered `accepted:false`; another user 403.
- Deadline nudges: timed 2 h window; afternoon 15:00; quiet hours (incl. across midnight) hold;
  dropped when allowed only after the deadline; real-time cap 5 and deadline cap 2; never twice
  per task per day; Done syncs Notion (enqueue); Move +1 day keeps the time; I'm on it stops
  nudges; DST day.
- Briefing question: created only when drafted; counted in the cap; expires end of day; answer →
  follow-up + decision memory record; no task changes.
- Notices: per item on single-item paths; one summary for onboarding / Notion new page; none when
  nothing created; Undo soft-deletes and is idempotent; never sent to Telegram.
- Typed answers: matches the right question among several; "just chat" stays chat; Reply hint wins;
  Reply to an answered question doesn't match; invalid `question_ref`/`option_id` ignored;
  **N-49: with a Notion question pending, "what's on my calendar?" gets a normal reply, and "it's
  for ClientPal" resolves the Notion question.**
- Telegram: `int:` callbacks; `telegram_message_id` saved after send.
- Verification (§7.12): for each refusal (expired, already answered, invalid option, duplicate at
  ask time) the sent text ends with the matching outcome line and never with a success claim; a
  typed pick that lost the race to a tap names the stored choice; the system prompt contains the
  "can't act" rule.
- AI events (§7.13): one `gen_ai.call` event per call with the expected fields for ok / error /
  budget_blocked; validation retries carry their attempt number; no message text in the event.
- Due time: validator (time without date → 422, clearing date clears time), sort order,
  extraction schema, dedup fill, Notion create/update.
- Settings route: quiet hours validation (start ≠ end), Telegram switch.
- Existing suites updated for the new `budget` parameter and the generalised chat draft.

---

## 12. Verification

1. Migration apply, `\d tasks users feed_message item_candidate`, `downgrade -1` → `upgrade head`.
2. `uv run pytest`, `uv run ruff check`, `uv run mypy src` (no new errors over the D-07 baseline of 13).
3. Live smoke script on the real Postgres + Redis: candidate rows written; batch creates ≤ 5
   interrupts and is idempotent under two concurrent runs; an expired interrupt refuses an answer;
   budget counter increments and blocks at the cap; nudge job respects quiet hours and caps.
4. App + worker walkthrough (LLM calls patched — no key): extraction with one sure and one unsure
   task → notice + candidate; briefing time passes → briefing, question, batch; answer each via
   `POST /feed/{id}/response`; Undo; nudge at 15:00 (clock-patched); budget hit → fixed reply and a
   deferred job visible in Redis.
5. Web: `pnpm typecheck`, unit tests, e2e for the due-time field; slow-3G/offline check.
6. **Not verifiable live yet:** real LLM output (question quality, typed matching, corrections —
   N-12), real Telegram Reply/buttons (N-22), real Google calendar (N-14).

---

## 13. Out of scope (logged in `scope-guard.md`)
- "Important email" and "goal behind pace" interrupts.
- Moving Notion questions into the interrupt queue (expiry/reminder/in-app).
- The AI decision log (D-09).
- Chat screen rendering (F1.2), per-type notification switches (1.13), learning from answers (Phase 3).
