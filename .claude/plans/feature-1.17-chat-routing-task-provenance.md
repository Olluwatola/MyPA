# Feature 1.17 — Chat routing fix + task provenance

**Status:** plan, awaiting Tola's sign-off. Written 2026-12-13. **§1 calls answered by Tola 2026-12-13:** quote = yes, backfill ids = yes, **goals too = yes**, log route = yes.
**Why:** a live chat on 2026-12-13 ("where did the Netflix task come from?") went badly. The assistant promised
a Gmail scan five times and never ran one. The database showed why: all 10 replies were single, tool-less
`conversation` calls. Three causes, plus the request to record where each task came from:

- **(a) Routing.** While today's briefing waits for a pick, `generate_chat_reply`
  (`core/llm/chat.py:166-169`) skips intake and sends *every* message to the tool-less simple reply.
- **(b) Honesty.** The simple reply's prompt (`core/llm/conversation.py:31`) never says it can't look things up
  or act, so the model pretends to.
- **(c) Tracing.** Even the agent can't say where a task came from: `search_tasks` hides `source`, and there is
  no tool to read a task's origin.
- **(d) Provenance.** A task keeps `source` and `memory_record_id` (summary only), but nothing that points back to the
  actual email, event, chat or Notion block, and nothing saying why it was created.

---

## §1 Calls for Tola — answered 2026-12-13 (store quote ✔, backfill ids ✔, tasks **and goals** ✔, log every route ✔)

1. **Store a short quote from the source on the task?**
   - **Recommended:** yes. The extraction call returns the phrase that made it a task (≤ 200 chars), stored as
     `origin.excerpt`.
   - **Exception:** never for Notion, to keep the "raw Notion text is never persisted" rule.
   - **Alternative:** ids and labels only, no quoted text.
2. **Backfill tasks that already exist?**
   - **Recommended:** fill the id only (`origin.ref`), joined from the tables that already link sources:
     - email and calendar: `ingestion_sync.memory_record_id → external_id`;
     - Notion: `notion_block_link`.
   - **What stays empty:** no subject or title. That would mean re-fetching from Google, which is out of scope.
   - **Alternative:** leave old tasks empty.
3. **Goals too?**
   - **Recommended:** tasks only. Goals can reuse the same column and schema later.
4. **Log the intake route in `ai_decision_log`?**
   - **Recommended:** yes. Today only agent runs are logged, which is why the simple-path replies left no trace.
     Every reply would get one row with its route (`simple` / `agent` / `plan`).

---

## Slice 1 — Routing + honesty, items (a) and (b)

- **`core/llm/chat.py` (`generate_chat_reply`):** stop skipping intake when `awaiting_pick`. Always run
  `classify_intake` (unless there is no user text).
  - When a briefing is waiting, intake gets one extra system line: "Today's briefing is waiting for the user's
    choice; a message that only picks or answers it is 'simple'."
  - A plain pick ("1", "the Netflix one") still goes to the simple path, which already detects picks
    (`BRIEFING_PICK_INSTRUCTIONS`).
  - Anything else goes to the agent, with its tools.
  - Accepted limit: a message that both picks *and* asks for something goes to the agent, so the pick isn't
    recorded. The briefing card's buttons still work. (`shortcut:` comment.)
- **`core/llm/conversation.py` (`SYSTEM_PROMPT`):** add one sentence: "In this reply you can't look anything up or
  take any action; never say you are searching, scanning or doing something — answer from what's shown, or say
  plainly you can't from here."
- **Decision log (if call 4 = yes):**
  - Migration: add `ai_decision_log.route` (nullable `String(10)`).
  - `record_agent_decision` takes `route`.
  - The simple path writes a row too (`steps=0`, `tools=[]`).
  - Bump `AGENT_PROMPT_VERSION`.
- **Tests (`tests/test_chat.py`):** the awaiting-pick test flips. It now expects intake to be called, with the
  hint. New tests: a non-pick message during an awaiting briefing reaches the agent; a pick still resolves the
  briefing.

## Slice 2 — Provenance captured when a task or goal is created, item (d)

- **Storage:** one nullable `origin` JSONB column on **both `tasks` and `goals`** (one migration). No new table: it is per-task, written once, and read
  with the task. Precedent: `users.onboarding_suggested_goals`.
- **Schema:** one shared `ItemOrigin` in a new `schemas/item_origin.py`, used by both tasks and goals, with all fields optional except `kind`:

  | field | email | calendar | conversation (extraction) | conversation (agent) | notion |
  |---|---|---|---|---|---|
  | `kind` | `email` | `calendar` | `conversation` | `chat_agent` | `notion` |
  | `ref` | Gmail message id | event id | conversation id | conversation id | block id |
  | `label` | "Subject — From" | event title | conversation title | conversation title | page title |
  | `occurred_at` | `internalDate` | event start | last turn time | user turn time | block edit time |
  | `url` | `mail.google.com/mail/u/0/#all/<threadId>` | `htmlLink` | in-app `/chat?c=<id>` | in-app `/chat?c=<id>` | `notion.so/<page>#<block>` |
  | `excerpt` | quote (call 1) | quote | quote | the user's words | **never** |
  | `confidence` | extraction score | extraction score | extraction score | — | classifier score |
  | `message_id` | — | — | last turn's id | triggering turn's id | — |

  - Manual tasks/goals: `origin = null`. `source = manual` already says it all.
  - Onboarding-accepted goals (`api/v1/onboarding.py`): `kind=onboarding`, `occurred_at` = accept time. No source ref: synthesis clusters many summaries and doesn't carry their ids (`shortcut:` comment, carry cluster record ids if wanted later).
  - Dedup fill-blanks never overwrites an existing `origin`; the first source wins.
- **Model and migration:**
  - `models/task.py` and `models/goal.py`: `origin: Mapped[dict | None] = mapped_column(JSONB, nullable=True, default=None)`.
  - Migration off the current head, verified with a round trip.
  - `TaskCreateInternal.origin`/`TaskRead.origin` and `GoalCreateInternal.origin`/`GoalRead.origin` added; `web/openapi.json` and `schema.d.ts` regenerated.
- **Extraction (`core/llm/extraction.py`):**
  - `run_memory_extraction_pipeline(..., origin: ItemOrigin | None = None)`: each created task **and goal** gets
    the source origin, plus that candidate's own `excerpt` and `confidence`.
  - `ExtractedTaskCandidate` and the goal candidate both gain `evidence: str | None` ("the shortest verbatim phrase from the source that
    makes this a task, ≤ 200 chars").
  - Bump `EXTRACTION_PROMPT_VERSION`.
- **Callers pass the origin:**
  - `core/integrations/jobs.py`: the two Gmail sites take message id, `threadId`, Subject/From headers and
    `internalDate`; the two calendar sites take event id, summary, start and `htmlLink`. `parse_gmail_message`
    already reads the headers, so it returns them too.
  - `core/memory/extraction_jobs.py`: conversation id and title, the last turn's id and time.
  - `api/v1/memory.py` passes none.
- **Notion (`core/notion/persistence.py` `_create_item`, task and goal branches):** block id, page id/title, url and the action's
  confidence. No excerpt.
- **Agent (`core/llm/agent_tools.py` `_create_task` and `_create_goal`):** `kind=chat_agent`, the conversation, and the user turn
  that triggered the run.
  - Handlers only receive `user_id`, so a module `ContextVar` carries the current turn. It is set in
    `_run_agent_reply` and in both resume paths, which have `agent_run.conversation_id`.
  - `shortcut:` comment: swap to an explicit tool-context argument if more tools need it.
- **Backfill (call 2 = yes):** a data step in the same migration fills `origin = {kind, ref}` on tasks and goals:
  email/calendar via `memory_record_id → ingestion_sync.external_id`, Notion via `notion_block_link` (`item_type`
  task/goal). Downgrade drops the columns.
- **Tests:**
  - Extraction: the origin and excerpt are written, and dedup keeps the first origin.
  - Each caller builds the right origin: Gmail fixture with headers, calendar fixture with `htmlLink`,
    conversation.
  - Notion: no excerpt is ever stored.
  - Agent `create_task`/`create_goal` record the conversation and turn; onboarding goals get `kind=onboarding`.
  - Migration round-trips.

## Slice 3 — Let the agent trace a task or goal, item (c)

- **`search_tasks` and `list_goals` output:** add the source and origin label/date, e.g. `- Fix Netflix account [open, urgency
  medium] — from email "Your Netflix sign-in" (Dec 2)`.
- **New read tool `get_item_origin(item_type, name)`** (task or goal) in `core/llm/agent_tools.py`:
  - Resolves the item by title with the existing `_resolve_one`.
  - Returns the origin fields, the memory record's summary, and the link.
  - No live Gmail/Calendar fetch: everything comes from the database.
  - Plus an `AGENT_STEP_PHRASES` entry ("Tracing where that task came from").
- **Access audit:** each `get_item_origin` call writes one `ai_access_audit` row (which item, why: "agent traced
  item origin"). That is personal data, read by the AI.
- **Tests:** tool output for each kind; an old task with no origin says "no source recorded"; the audit row is
  written; the tool is scoped to `user_id`.

---

## The four logging services

1. **Decision log:** extended. The intake route is logged for every reply (call 4), and `get_item_origin`
   appears in the agent's `tools` list like any other tool.
2. **Redaction audit:** not applicable. MyPA has no de-identification pass (same as the briefing, goals and Notion
   audits). Call 1 means a short quote of email or chat text is stored on the task: that's a data-retention choice,
   not redaction.
3. **PHI/PII access audit:** applies. `get_item_origin` writes an `ai_access_audit` row per read. Capturing an
   origin at create time reads nothing new; the pipeline already had the email or event.
4. **LLM budget:**
   - **Intake:** it now also runs while a briefing waits, adding about one low-tier call per message.
   - **Evidence field:** adds a few output tokens per extraction.
   - **The tool:** makes no LLM call.
   - **At the cap:** unchanged, the existing fixed "daily limit" reply.

## Order, branch, verification

- **Branch:** `feat/chat-routing-task-provenance` off `main`. **Prerequisite:** the uncommitted OpenRouter work
  on `feat/openrouter-provider` is committed (or merged) first, so the live check can keep using OpenRouter.
- **Order:** slice 1 → 2 → 3, one commit each. After each, ruff, mypy and pytest are green, and any migration is
  round-tripped on the real `mypa-db`.
- **Live check:**
  - Re-ask "where did the Netflix task come from?" with the briefing still unanswered. Expect: intake routes to
    the agent, it calls `get_item_origin`, and the reply names the source. The current Netflix task predates
    this, so with the backfill it shows the email id; without it, "no source recorded".
  - Then create a task by chat and confirm its `origin` row.
  - Gmail/Calendar ingestion stays mock-tested: local Gmail push can't work (N-15).

## Not in scope

- Live Gmail/Calendar search tools for the agent.
- Showing the origin in the Tasks UI (a natural follow-up: "From: email … · Dec 2" with the link).
- Fixing a failed chat job leaving the UI on the thinking dots (seen 2026-12-13, separate fix).
