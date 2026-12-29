# 1.21: model prices, calendar size limits, deleting chats (issues 19, 22, 23)

Plan only, written 2026-12-28. No code was changed. Status: awaiting sign-off.

**Branch.** 1.20 is still uncommitted on `feat/issues-10-18` (68 changed or new paths). Build 1.21 only after
1.20 is committed, on a new branch from it. New migrations chain on 1.20's migration head.

**Database.** MyPA's Postgres is on port **5434**. `backend/src/.env` says 5432, which belongs to another project.
Every command that touches a database (run, migrate, eval) sets `POSTGRES_PORT=5434`.

## 1. Re-check against the current code

| Claim | Result |
|---|---|
| 19: Haiku 5.5 has no price, spend recorded as $0 | **Open.** 6 ledger rows on `anthropic/claude-haiku-5.5` (19,186 in / 3,213 out tokens), all 2026-12-13, all $0 |
| 19 / N-70: Gemma has no price | **Open, but $0 is correct** for `google/gemma-4-26b-a4b-it:free`. Only the warning is wrong. No Gemma rows stored |
| 22 / N-52: calendar description and attendees unbounded | **Open.** `parse_calendar_event` has no limit |
| 23 / N-34: no delete for stored feed-message memory | **Partly fixed.** Learned memory can already be viewed and deleted (`/memory` API and Settings > Memory). Chat messages cannot. `feed_message` no longer exists; it is now `message` |

Found while checking:
- **Long events lose their title and date in extraction.** Extraction keeps the *last* 12,000 characters, and the
  description is last in the event text, so a long description pushes `Event:` and `When:` out.
- **"Clear all" says it erases conversation history. It does not.** `DELETE /memory` removes memory records only.
- **Other prices are wrong.** `claude-opus-5` (direct and OpenRouter), `claude-sonnet-5`,
  `gemini-3.1-pro-preview`, `gemini-3.5-flash-lite`.
- **Deleting a conversation today would also delete its AI decision log** (`ON DELETE CASCADE`).

## 2. Your decisions (2026-12-28)

| Topic | Decision |
|---|---|
| What to delete | One whole conversation, and "Clear all" also removes all conversations |
| Tasks and goals made from a chat | Keep them; remove the quote and the link |
| Learned facts from a chat | Keep them (they record no conversation). Deleted on the Memory screen |
| Undo | Permanent, with a confirm box |
| Screen or API | Web button |
| "Clear all" and briefing rules | **Keep the rules** |
| Cost on OpenRouter | Save the amount OpenRouter reports in each reply |
| Typed price rows | Check and fix all |
| Past $0 rows | Correct them |
| Event limits | Description 2,000 chars, 20 guests, title and location 300 |
| Logging | Keep the decision log on delete; record deletes and event cuts |

## 3. Issue 19: prices

### Prices read on 2026-12-28 (USD per million tokens, input / output)

| Row in `MODEL_PRICES` | Now | Should be | Source |
|---|---|---|---|
| `anthropic/claude-haiku-5.5` | missing | 0.10 / 0.50 | [OpenRouter models API](https://openrouter.ai/api/v1/models) |
| `claude-haiku-5-5` | missing | 0.10 / 0.50 | [Claude pricing](https://platform.claude.com/docs/en/about-claude/pricing) |
| `google/gemma-4-26b-a4b-it:free` | missing | 0 / 0 | OpenRouter models API |
| `anthropic/claude-opus-5` | 15 / 75 | 5 / 25 | OpenRouter models API |
| `claude-opus-5` | 15 / 75 | 5 / 25 | Claude pricing |
| `claude-sonnet-5` | 3 / 15 | 2 / 10 | Claude pricing |
| `claude-haiku-4-5` | 1 / 5 | unchanged | Claude pricing |
| `gpt-5` | 1.25 / 10 | unchanged | [OpenAI gpt-5](https://developers.openai.com/api/docs/models/gpt-5) |
| `gpt-5-mini`, `openai/gpt-5-mini` | 0.25 / 2 | unchanged | [OpenAI gpt-5-mini](https://developers.openai.com/api/docs/models/gpt-5-mini), OpenRouter |
| `gpt-5-nano`, `openai/gpt-5-nano` | 0.05 / 0.40 | unchanged | [OpenAI gpt-5-nano](https://developers.openai.com/api/docs/models/gpt-5-nano), OpenRouter |
| `gemini-3.5-flash-lite` | 0.10 / 0.40 | 0.30 / 2.50 | [Gemini pricing](https://ai.google.dev/gemini-api/docs/pricing) |
| `gemini-3.1-pro-preview` | 1.25 / 10 | 2.00 / 12.00 (prompts up to 200k) | Gemini pricing |
| `gemini-3.5-flash` | 0.30 / 2.50 | **not verified**: not on the page. Keep, with a comment | Gemini pricing |

Haiku 5.5 costs 0.50 / 2.50 above 100,000 prompt tokens (Gemini Pro also has a higher tier). Our inputs are capped
far below that, so only the base rate goes in, with a `shortcut:` comment. `PRICE_VERSION` becomes `2026-12-28`.

### Charge from the reply
- OpenRouter always returns `usage.cost`, in credits (1 credit = $1)
  ([usage accounting](https://openrouter.ai/docs/cookbook/administration/usage-accounting)). No extra request.
- `LlmUsage` (provider result) gets `cost_usd: Decimal | None`. The OpenAI-compatible adapter fills it from
  `usage.cost` only when the provider is `openrouter`.
- `record_usage` stores it when present, with `price_version="openrouter"`; otherwise `cost_for` as today.
  A reported `0` is kept as `0` (check `is not None`).
- No price list is downloaded or cached: the reply is exact, a list is an estimate.
- Not checked: whether `usage.cost` includes OpenRouter's credit-purchase fee (the docs do not say).

### Past rows
One Alembic data migration: for `model = 'anthropic/claude-haiku-5.5' AND cost_usd = 0`, set
`cost_usd = (prompt_tokens * 0.10 + completion_tokens * 0.50) / 1e6`, `price_version = '2026-12-28'`.
6 rows, about $0.0035 in total. This is list price, not the amount actually charged. It is a one-off exception to
"cost is frozen at write time" (2026-11-28). The 15 `gemini-3.5-flash-lite` rows were priced too low; they are
**not** changed (about $0.0003 under).

**Daily cap: not affected.** `LLM_DAILY_TOKEN_CAP` counts tokens, not dollars, and is 0 (off) here. No web screen
shows cost; it is only in `GET /api/v1/usage`.

## 4. Issue 22: calendar limits

Follows the existing pattern (a settings value and a character or item cap, with a log line).

| Setting | Value |
|---|---|
| `CALENDAR_DESCRIPTION_MAX_CHARS` | 2000 |
| `CALENDAR_MAX_ATTENDEES` | 20 |
| `CALENDAR_FIELD_MAX_CHARS` (title, location) | 300 |

Applied inside `parse_calendar_event`, so extraction, onboarding, `read_calendar`, `simulate_schedule` and the
agent's event tools get it from one place. The same title cap and guest cap apply to the two places that build event
text themselves: `find_events` and the briefing's event snapshot.

What gets cut (invented event):

```text
Event: Quarterly planning
When: 2026-02-03T10:00:00+01:00 - 2026-02-03T11:00:00+01:00
Location: Room 4
Attendees: a@x.test, b@x.test, ... (20 addresses) +35 more
Description: <first 2000 characters, cut at a space>…
```

- Everything under the limits stays byte for byte the same.
- The text is what `ingestion_sync` fingerprints, so **over-limit events are read once more** after this ships.
  Duplicate checks apply; no other events are re-read. An edit made only beyond the cut is no longer noticed.
- A task written below character 2,000 of a description is missed.
- A cut guest is not in the text the agent saw, so it cannot invite them without `find_contact` or your typing it.
- Cuts are logged with counts only (how many characters or guests), no content.
- The names in the "Google will email: …" confirmation are **never** cut.

**One addition to veto if you prefer:** `read_calendar` has no limit on the *number* of events. Proposed: the same
30 as `find_events` (`EVENT_LIMIT`), ending "+N more events".

Out of scope: stripping HTML from descriptions. Real event sizes were not measured (only summaries are stored).

## 5. Issue 23: deleting chats

### What is stored today

| Where | What | On conversation delete | "Clear all" |
|---|---|---|---|
| `message` | all chat text, briefings, cards (67 rows) | removed (cascade) | removed |
| `conversation` | title (from your first message), summary (12) | removed | removed |
| `agent_run` | paused run with its transcript | removed (cascade) | removed |
| `ai_decision_log` | ids and outcomes only | **kept**, link set to null | kept |
| `tasks.origin`, `goals.origin` | quote, chat title, link, message id | **scrubbed** | scrubbed |
| `memory_extraction_record` + `embeddings` | learned facts, summaries (31) | kept | removed (as today) |
| `briefing_correction` | briefing rules | kept | **kept** |
| `telegram_link` | current conversation pointer | set to null (cascade) | set to null |
| `ai_redaction_audit`, `ai_access_audit`, `llm_usage` | counts, ids, tokens | kept | kept |
| `ingestion_sync`, Notion sync tables | fingerprints, Notion mirror | not chat data, kept | kept |
| tasks, goals, connected accounts | your own items | kept | kept |

Outside MyPA: Telegram keeps its own copy of messages, and model providers keep what was sent under their own
policy. Deleting here does not reach them; the confirm box says Telegram keeps its copy. Database backups and dumps
(for example `project-manager/mypa-before-1.16.dump`) are not rewritten.

### API
- `DELETE /api/v1/conversations/{id}`, 204. Same ownership check as the other conversation routes.
  In one transaction: scrub origins, delete the row (the database cascades), write the log line.
- Origin scrub (tasks and goals, including soft-deleted ones, where `origin.kind = 'conversation'` and `origin.ref`
  is this id): keep `kind`, `occurred_at`, `confidence`; remove `ref`, `label`, `url`, `excerpt`, `message_id`.
  `label` goes too because it is the chat title, which comes from your message. Task titles and descriptions stay.
- `DELETE /api/v1/memory` also deletes all conversations and scrubs all conversation origins. The response gains
  `conversations` next to `deleted`.
- Migration: `ai_decision_log.conversation_id` becomes `ON DELETE SET NULL`.

### Web
- A delete button (keyboard reachable, labelled) on each item in `conversation-list.tsx`, using the existing
  `ConfirmDialog`: "Delete this conversation? Its messages are erased. Tasks, goals and learned facts stay.
  Telegram keeps its own copy. This can't be undone."
- Deleting the open conversation goes to `/chat`. The list and feed caches are refreshed.
- "Clear all" text becomes: "This erases your conversations and everything MyPA has learned about you. Tasks,
  goals, briefing rules and your account stay. It can't be undone." It also refreshes the chat caches.
- Regenerate `openapi.json` and `schema.d.ts`.

### Things the build must check (read by name only so far)
Each gets a test that deletes first, then runs:
- jobs already queued for the chat (reply, confirmation resume, extraction) do nothing instead of erroring or
  retrying, including a delete that lands while extraction is running;
- old Telegram buttons on a deleted card answer politely;
- a deleted *clarification* chat does not leave a Notion block waiting for an answer forever;
- deleting today's briefing chat does not send the briefing again (it is guarded by `last_briefing_sent_at`).

## 6. The four logging services

No fix adds or changes a model call.

| Service | 19 prices | 22 caps | 23 delete |
|---|---|---|---|
| Decision log | n/a: no AI decision | n/a: code cuts, not the AI (app log, counts only) | One row per delete: action, conversation id, counts. Old rows survive |
| Redaction audit | n/a: nothing sent to a model changes | n/a: caps run before masking; masking is unchanged | n/a: nothing is sent to a model |
| PHI/PII access audit | n/a: no records read | n/a: the same events are read, less of each | n/a: the AI reads nothing; this is you deleting |
| LLM budget | Ledger money becomes right; the token cap is unchanged | Fewer tokens; cap unchanged | n/a: no model call |

The delete row uses the existing `ai_decision_log` columns: `prompt_version="user-delete"`, `steps=0`,
`verified=false`, `tools=[{"tool": "delete_conversation" | "clear_all", "ok": true, "id": ..., "messages": n}]`.
All four services exist in MyPA.

**Added model cost: none.** A long event now sends about 2,000 characters of description instead of up to 12,000,
a saving of roughly 2,500 tokens per such event. At the daily cap nothing changes.

## 7. Proof

| Fix | Tests | Must not change |
|---|---|---|
| Price rows | `test_llm_pricing.py`: every row in section 3, and every configured model has a price | unknown model still costs 0 with a warning |
| Reply cost | adapter and `record_usage` tests: cost present, `0`, missing, non-OpenRouter | token counts; a ledger failure never fails the call |
| Past rows | run upgrade on a copy of the 5434 data: 6 rows change, sum about 0.003525 | all other rows identical (compare before and after) |
| Caps | 10,000-char description, 300 guests, 1,000-char title; a long event keeps `Event:` and `When:` in the extraction input | a short event's text is identical to today's (fixed expected string) |
| Delete API | real-database test: two users, two chats; counts per table; origins scrubbed; decision log kept | other user's and other chat's rows; tasks, goals, memories; 403 on someone else's chat |
| Clear all | same, plus rules | briefing rules, tasks, goals, connections |

Live checks, with invented inputs only:
- One OpenRouter call, then compare the stored cost with OpenRouter's activity page.
- One extraction on an invented 15,000-character event with a task near the top, before and after: before, title and
  date are lost; after, they are there. Under $0.001.
- Browser (web on 3000/3001, a test account): delete a conversation that is not open, delete the open one, cancel the
  confirm box, check the task it created still exists without a quote, run "Clear all", check the rules remain.
  Keyboard only for one pass. Look at it at phone width.

## 8. Slices, smallest first

1. **Price rows** (19): the table, `PRICE_VERSION`, tests.
2. **Calendar caps** (22).
3. **Cost from the OpenRouter reply** (19).
4. **Past rows migration** (19).
5. **Delete one conversation, API** (23): route, origin scrub, FK migration, log row, job checks.
6. **Delete button in the web app** (23) and browser check.
7. **Clear all removes conversations** (23): API and dialog text.

## 9. Out of scope

Deleting a single message (task 2.8); a trash or undo; recording which chat a learned fact came from; deleting
Telegram's copy; account deletion; correcting past Gemini rows; downloading a price list; a long-prompt price tier;
HTML stripping in event descriptions; N-70's other live checks.
