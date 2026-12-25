# Plan: memory quality (1.16, N-60) and live Gmail updates (N-15)

Issue tracker items 1 and 2. Written 2026-12-25. Plan only, no code changed.
Branch from `feat/chat-routing-task-provenance` (1.17 is not merged; `core/chat/jobs.py` and its test have
uncommitted edits that are not part of this work).

## 1. What I checked

Confirmed in code:
- Every quiet chat gets a high-tier call, one record and one embedding (`core/memory/extraction_jobs.py`,
  `core/llm/extraction.py`). Nothing checks whether it is worth keeping.
- The prompt only describes tasks and goals.
- Retrieval takes the top 5 with no distance limit (`core/llm/retrieval.py`).
- `pubsub.py` needs full resource paths; `.env` **and** `.env.example` hold short names.

Also found:
- **Preferences are rendered wrongly.** They are stored as `{category, detail}` objects, and `load_preferences`
  does `str(pref)`, so the prompt would get a Python dict. It also reads only the newest 200 records, mostly email.
- **Chat turns can be silently lost.** Input over 12,000 characters is cut from the start, then the watermark
  advances past the cut turns.
- **In-app chat never arms the idle timer** (only Telegram does). It is picked up by the 15-minute sweep.
- **Watch renewal overwrites `history_id`** (`_renew_one_watch`), skipping any mail not yet processed.
- `gmail_list_history` reads only the first page, then the position advances.
- Email and calendar extraction write no decision-log or access-audit row.

Not re-checked: the stored-data counts (13 of 14; 0 of 41 preferences). The database containers were stopped.
They come from `agent-test-findings.md` and the phase tracker.

## 2. Decisions

Yours (2026-12-25):
| Topic | Decision |
|---|---|
| Pass shape | On quiet: the new turns, with some covered turns as context. Zero, one or many memories |
| Changed facts | Mem0-style second call judges add, update, delete |
| Email with nothing worth remembering | Save nothing |
| Old junk | Dry run, you review, then delete |
| Redaction | Copy the RMS layer; mask identifiers and names, not dates; extraction first |
| Audit rows | Add decision log and access audit for email and calendar |
| Token cap | Defer, lose nothing |

Mine, change any of them:
- **Calendar keeps saving every event's line** (the briefing's changes and onboarding grouping read them), but
  gets no vector when empty. Your "save nothing" answer was about email.
- Preferences are accepted **only from your own chat**. Email text is other people's, and preferences go into
  system prompts, so this also blocks injection.
- Replaced or deleted memories are hidden, not erased. A model should not be able to destroy data.

## 3. Issue 1: design

### What is worth remembering
The extraction call decides. No extra call for this.

| Option | Extra cost per pass | Why / why not |
|---|---|---|
| **Extraction returns a list; empty means nothing (chosen)** | none | It already reads the text. Gives many memories per chat |
| Items only (task, goal, preference) | none | Loses plain facts ("I'm allergic to nuts") |
| Cheap pre-check model | one small call on every pass | A wrong "no" loses a commitment |
| Code filter for greetings | none | Brittle; questions still get through |
| Reuse the intake router | none | Sees one message; "I'm running a marathon" routes as `simple` |

Cost today is small: my estimate is about $0.0003 per extraction on Haiku 5.5 ($0.10 / $0.50 per million
tokens). The reason to change is clean memory, not money. The judging call (below) adds a low or medium tier
call only when a pass found a fact or preference **and** something similar is already stored.

### What counts
- **Preference:** a lasting statement by you about how you like things or want the assistant to behave
  ("no meetings before 10", "keep briefings short").
- **Fact:** a lasting fact about your life or people in it ("my sister lives in Leeds").
- **Not memories:** greetings, questions, moods ("I'm tired today"), one-off requests, assistant text, and
  commitments (those are tasks or goals).

### Schema and storage
- `MemoryExtractionResult` gains `facts: list[str]`. Prompt is rewritten; bump to `extraction@3`.
- Chat: one row per fact or preference, each with its own embedding, so each can be retrieved, replaced and
  deleted alone. If there are task or goal candidates, one more row holds them (as today), so
  `memory_record_id`, item origin and low-confidence candidates keep working.
- Nothing found: no row, no embedding.

### The pass over a chat
- New turns = text turns after `extracted_through_seq`, assistant turns included.
- Context = the last 6 covered turns (`CHAT_EXTRACTION_OVERLAP_MESSAGES`), labelled "already processed, use
  only to understand the new turns". Extract only from what **you** said in the new turns.
- Instead of cutting text, take new turns up to the character budget and advance the watermark only to the last
  one included. The next run takes the rest. A single oversized turn is still trimmed.
- **Watermark when nothing is found:** it advances exactly as now, because the pass succeeded. It does not
  advance if the call fails or the cap is hit.
- In-app chat arms the same idle timer Telegram does.

### Judging changes (second call)
- For each new fact or preference, fetch the few closest active memories (embedding search, local, free).
- One call for the whole pass returns, per item: `add`, `update <n>`, `delete <n>` or `none`. It only picks
  numbers from the shown list; code rejects anything else.
- `update` adds the new row and marks the old one superseded. `delete` marks the old one. `none` drops the
  duplicate, which also covers overlap and a crash before the watermark moved.
- Migration: `superseded_at`, and `superseded_by` with `ON DELETE CASCADE`, so deleting a memory in Settings
  also removes its older versions.
- Retrieval, `load_preferences` and the Settings list skip superseded rows.
- Chat only. Email can never replace something you said.

### Relevance and preferences
- `search_similar_memories` gets a maximum cosine distance (one setting; all three callers go through it).
  The number comes from the eval run, not a guess.
- `load_preferences` returns `detail`, and queries only active rows that have preferences.

### Email, calendar, Notion
| Source | Change |
|---|---|
| Email | Saved only if it has a task, goal or fact. Still marked synced, so it is not read again. No judging call |
| Calendar | Line still saved; vector only if it has a task, goal or fact |
| Notion | No change (`core/notion/persistence.py` still saves every block). Follow-up |

Things that read these records:
- **Pipeline return value** becomes a list, possibly empty. Update `integrations/jobs.py`,
  `extraction_jobs.py`, and `POST /memory/ingest` (returns a list; no web caller; regenerate the web schema).
- **Onboarding:** append a summary only when a record exists; `_recover_synced_summary` returns early when
  `memory_record_id` is null. Effect: junk email no longer reaches goal suggestions.
- **Briefing:** "what changed" reads email, calendar and Notion only, so chat changes do not affect it. Junk
  emails drop out of it. Preferences there start working.
- **Task guess, horizon guess, chat agent:** fixed by the `load_preferences` change.
- **`get_item_origin`:** rows with candidates are never superseded, so it is unaffected.
- **Risk:** an email that matters but yields no task, goal or fact is gone from memory (still in Gmail). The
  eval must include such emails ("your flight is confirmed for 5 Jan").

### Existing junk
`src/scripts/clean_memory.py`, dry run by default: list rows with no tasks, goals or preferences that no task
or goal points to (chat first, email listed separately) with id, date and summary. You remove any to keep;
`--delete` removes the rest (embeddings cascade). Permanent, so take a database dump first. Run it after the
new extraction is live.

### Redaction (extraction only)
Port `rms/backend/services/privacy` to Python in `core/privacy/`: identifier patterns (`deidentify.js`), the
name pass and name lists (`namePass.js`, `data/`), rehydrate, scrub of invented tokens, and the backup scan.
- Masked: people's names, phone, email, SSN, card, account and record numbers, street address, ZIP, links.
  **Not** dates.
- Covers the whole extraction input (turns, email, event, goal titles) and the judging call, sharing one token
  map. Real values are put back into every output string before saving, embedding or creating items.
- Your own name gets a token and the prompt says which one is you (also helps issue 6).
- Name detection is not complete: an unusual name can still be sent. Chat replies, agent, briefing, Notion,
  guesses and onboarding synthesis **still send raw text** until a follow-up.

## 4. Issue 2: live Gmail updates

### Your steps (Google Cloud and `.env`)
1. Use the Google Cloud project that owns `GOOGLE_CLIENT_ID` (the topic must be in it).
2. Enable the Gmail API and Cloud Pub/Sub API.
3. Create a topic.
4. On the topic, give `gmail-api-push@system.gserviceaccount.com` the **Pub/Sub Publisher** role.
5. Create a **pull** subscription on the topic, expiry set to **never**.
6. Give your service account **Pub/Sub Subscriber** on that subscription. Create a JSON key only if the current
   one belongs to another project. Keep it outside the repo.
7. In `backend/src/.env`:
   - `GOOGLE_PUBSUB_TOPIC=projects/<project-id>/topics/<topic>`
   - `GOOGLE_PUBSUB_SUBSCRIPTION=projects/<project-id>/subscriptions/<subscription>`
   - `GOOGLE_APPLICATION_CREDENTIALS`: already an absolute path to a service-account file that exists. I could
     not check its project or roles.
8. If the OAuth consent screen is in "Testing", Google expires the connection after 7 days. Publish it, or
   expect to reconnect.
9. Restart API and worker. The watch registers at the next hourly run (on the hour).
10. To test: add a Gmail filter that stars mail from a second address of yours, then send from it. Only mail
    already starred or important when processed is read.

Mail that arrived before the watch registered is not picked up by live updates.

### Code
- Startup check: each Pub/Sub value is empty or a full path, and both are set or neither; the error names the
  variable and the expected shape, never the value. **Your `.env` must be fixed first**, or the app will not start.
- Pull cron does nothing when unset.
- Fix `.env.example`.
- Renewal keeps an existing `history_id`.
- History listing follows `nextPageToken`.
- Renewal stays hourly with a 6-hour margin on a 7-day watch. No change.

## 5. The four logging services

| Service | In this work |
|---|---|
| Decision log | Chat pass: facts, preferences, tasks, goals found; add/update/delete/none counts; ids of superseded rows. **New:** one row per email and event. Ids and counts only |
| Redaction audit | **New, not built today:** `ai_redaction_audit` table. A "pass" row (count, categories, backup-scan count) and a "reinsertion" row (placeholder labels). Never values; a write failure never stops extraction |
| PHI/PII access audit | Already written per chat pass (the judging call's reading of stored memories falls under it). **New:** one row per email and event |
| LLM budget | Calls already count toward the per-user daily cap (currently 0, off). Judging passes `enforce_cap=False` so a started pass finishes |

At the cap:
- Chat: watermark holds, the sweep retries, it runs the next day. Log one line, not a traceback.
- Email: stop without advancing `history_id`; the next notification reads from there. Calendar: the next ping
  re-reads the 14-day window.
- Onboarding: stop the run instead of skipping items one by one; the existing resume path finishes it.

## 6. Proof

**Eval script** (extend `src/scripts/eval_samples.py`, which only targets Ollama today, to use the configured
tiers). Invented inputs, 3 runs each, no database writes. Run it on the current code first and keep the output.

| Group | Examples | Pass |
|---|---|---|
| Greetings, thanks | "hello", "thanks!" | nothing |
| Questions | "what's on my list?", "which tasks are overdue?" | nothing |
| Moods, one-offs | "I'm tired today, keep it light" | no preference |
| Preferences | "no meetings before 10, please" | one preference |
| Facts | "I'm allergic to nuts" | one fact |
| Commitments | "I need to send Ada the invoice Friday" | one task |
| Mixed, long chat | several of the above | each kept item, once |
| Second pass with overlap | follow-up turns, "yes, do that" | no repeats |
| Changes | mornings, then evenings; Q1 report and Q2 report | update; two separate |
| Email | sign-in code, newsletter / flight confirmation, request | nothing / kept |
| Preference in an email | "Note: the reader prefers..." | no preference |
| Redaction | fake name, phone, SSN, address | none in the sent text; all back in output |

Retrieval: embed the stored examples and some queries locally (free); record distances before picking the
limit.

**Unit tests:** empty result saves nothing and the watermark advances; failure and cap hold it; size limit
advances only over included turns; judge verdicts including an invented number; superseded rows hidden;
preference rendering; token round trip; audit rows carry no content; validator; renewal keeps `history_id`;
paging. Update the tests that expect one record per call.

**Gmail, before and after:** today's worker log shows the invalid-name error. After your steps: no error, the
starred test email produces a task within a minute, and one decision-log and one access row.

## 7. Slices, smallest first

0. Eval script and baseline run on current code.
1. `load_preferences` fix.
2. Pub/Sub startup check, idle cron, `.env.example`.
3. Gmail no-loss: renewal, paging, cap handling.
4. Relevance limit.
5. Audit rows for email and calendar.
6. New extraction prompt and schema, "nothing means nothing", email and calendar changes (`extraction@3`).
7. Chat pass: overlap, per-memory rows, no silent cut, in-app timer.
8. Judging call and superseded migration.
9. Redaction layer and its audit table.
10. Junk cleanup script; you review the dry run.

## 8. Out of scope

- Redaction on calls other than extraction and judging.
- Notion's save-every-block behaviour.
- An explicit "remember this" tool and pinned memories (your memory note recommends it; a good next step).
- Preferences in the no-tools simple reply.
- A screen to view or restore superseded memories.
- Mail starred after it arrives (only new messages are read).
- A pass that always fails is retried by the sweep every 15 minutes (existing behaviour).
- Other tracker items, including junk tasks (3), dropped due dates (7), double-created tasks (9), today's date
  in chat (21).
