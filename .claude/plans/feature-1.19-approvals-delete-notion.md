# 1.19: web approvals, delete from chat, Notion crash (issues 4, 5, 8, 20)

Planned 2026-12-27. Plan only, nothing is built. Base: branch `feat/extraction-batch` (a326d48).
Paths are under `backend/src/app/` unless said otherwise. The MyPA database is on **port 5434**.
`backend/src/.env` says 5432, which belongs to another project: every run below overrides
`POSTGRES_PORT=5434` and the Redis ports to 6380 in the environment (environment beats `.env`).

## 1. What I checked

### Issue 4: confirmed
- `core/chat/jobs.py::run_chat_reply` stores a confirmation as a plain `text` message; `reply_markup` is dropped.
- `POST /feed/{id}/response` accepts only `briefing` and `interrupt`.
- `task_confirmation` already exists as a message type, and the web already draws one-tap pills for it
  (`web/src/components/chat/message-list.tsx`). Nothing ever creates one.
- `resume_agent_run` already accepts `chat_id=None` (deliver in-app).
- Nothing expires a paused run.
- The claim in `resume_agent_run` is read-then-write, so two taps at once could both run the write.
- If the resumed run fails after the claim (model error, daily cap), the action may have run, no reply is sent
  and the run stays `running`.

### Issue 8: confirmed
No delete tool. Write tools: `create_task`, `complete_task`, `create_goal`, `update_goal_status`,
`link_task_to_goal`. REST delete is a soft delete for both tasks and goals; there is no restore anywhere.

### Issue 5: the three causes confirmed, more found
Worker logs (all rotations): `OverflowError` 12, `TypeError: 'NotionBlockSync' object is not subscriptable`
21, `PendingRollbackError` 351 (372 failed blocks = 351 + 21).

| # | Root cause | Where |
|---|---|---|
| A | `compute_simhash` returns an unsigned 64-bit number; the column is a signed BigInteger | `core/notion/simhash.py` |
| B | No `db.rollback()` after a failed block, page or connection, so every later one fails | `core/notion/jobs.py`, `initial_extraction.py` |
| C | `crud_notion_block_sync.create` has no `schema_to_select`, so it returns a model, then `["id"]`. Tests mock it as a dict, which hid it | `core/notion/edit_gate.py:238-248` |
| D | The watermark is saved **before** classification (and for errored blocks on the new-page path), so a failed block is skipped forever | `edit_gate.py`, `initial_extraction.py` |
| E | By reading, not in logs: a revoked page shared again makes reconcile `create` a duplicate row and hit `uq_notion_shared_page_user_page`, aborting the whole check | `core/notion/jobs.py::reconcile_notion_connection` |
| F | By reading: the edit path sends empty lines, dividers and headings to the high-tier model | `edit_gate.py` |

Database today: 35 watermarks (23 are empty text), 0 block links, 0 Notion memory records, 0
`notion_classification` usage rows. All 35 blocks are on 14 pages revoked on 2026-12-13. The one page still
shared has none of them. I did not find why they were revoked (the search calls in the log returned 200).

## 2. Your decisions (2026-12-27)

| Question | Decision |
|---|---|
| Unanswered approval | Expires after 24 hours |
| Web buttons | Yes, No, Always. Delete never offers Always |
| Delete | Always asks first; "bring it back" restores |
| Several matches | List all, tick one or more, delete those |
| Issue 20 | Included: a decision-log line when it asks and when answered |
| Masking | Mask Notion text before it goes to the model (in scope) |
| Daily cap, Notion | Stop, leave blocks unmarked, next check retries |
| Daily cap, approval | The action runs and the reply is still written |
| Old Notion pages | You share them again in Notion, then every block is processed |
| Access audit | Delete and restore write one entry per matched item |

Defaults I chose, say if wrong: a ticked Notion checkbox creates no task; delete covers goals as well as tasks.

## 3. Design

### 3.1 Approvals (4, 20)
- **One record for both channels.** A confirmation is stored as a `task_confirmation` message with options
  `y` Yes, `n` No, `a` Always and the `agent_run_id`, by one function next to `post_interrupt`. It replaces the
  plain-text copy at both places that write one (first suspension, and a second one during a resume).
  `run_chat_reply` publishes it. The web renders it with no change.
- **History must still include it.** `core/llm/context.py`, `core/llm/conversation.py` read `type="text"` only;
  they also take `task_confirmation`, or the model forgets it asked.
- **Answering.** `POST /feed/{id}/response` accepts `task_confirmation` (option only, no typed text). The
  Telegram tap and the web call one shared function:
  1. older than 24 h (age of the question message): mark the run `done`, post "That request expired. Ask me
     again." Nothing runs.
  2. otherwise claim with one `UPDATE ... WHERE status='awaiting_confirmation' RETURNING`; record the answer
     with `resolve_message`; enqueue `resume_agent_run`.
  A second click, or a tap after the other channel answered, claims nothing and changes nothing.
- **Failure after claim.** `resume_agent_run` catches, rolls back, marks the run `done`, sends "Something went
  wrong after you approved. Check before asking again."
- **Cap.** A confirm resume passes `enforce_cap=False` through `resume_agent` (the gateway already has it).
- **Ignored.** Stays on screen; expiry is checked when tapped, so no cron.
- **Out of date.** Expiry covers age. Delete binds to item ids when it asks. `complete_task` still matches by
  title when it runs; if that is now missing or ambiguous it fails and says so.
- **1.18 follow-on.** Web confirmations are now answerable, so call `mark_handled` for them as for Telegram
  (drop the channel conditions in `core/llm/chat.py` and `core/telegram/jobs.py`).

### 3.2 Delete and restore (8)
- New tools `delete_items(item_type, query)` and `restore_item(item_type, query)` in `agent_tools.py`. The
  prompt says: never use `complete_task` when asked to delete.
- Unlike the other writes, matching happens **before** asking, so you approve named items:
  - no match: say so.
  - one: "Delete task “Go to gym”?" Yes / No.
  - several: multi-select of the titles plus "Keep them all". Ticking is the approval; no second prompt.
    Typed text deletes nothing. More than 9: ask you to narrow it.
- The matched ids are saved in the paused run; code deletes those ids only. A stored "Always" grant is
  ignored for delete, and `a` is refused for it.
- Both kinds of delete question expire after 24 h.
- Delete reuses the REST behaviour (move the goal route's unlink-then-delete into one shared function).
  Notion is never written to. Restore sets `is_deleted=False, deleted_at=None`, newest first, same picker.
- Known limit: restoring a goal does not re-link the tasks that deleting it unlinked. The reply says so.
- Unchanged: a deleted title still blocks look-alike extraction for 60 days.

### 3.3 Notion (5)
- A: return a signed 64-bit value; `hamming_distance` masks to 64 bits. Stored values are all below the signed
  limit, so none change.
- B: `await db.rollback()` in each `except` of the four loops.
- C: read the id from the returned object. Change the tests' mock to match.
- D: if classification or saving raises, delete the new watermark or restore the old one, then re-raise. The
  new-page path writes no watermark for errored blocks. This takes the needed half of issue 17.
- Cap: `BudgetExceededError` stops the block and page loops. Unmarked blocks are picked up by the next daily
  or pre-briefing check.
- E: reuse the OAuth callback's `_sync_shared_pages` logic (un-revoke, else create) in reconcile.
- F: apply `_is_actionable_candidate` to new blocks on the edit path (still watermarked).
- A new block that is a ticked `to_do` is watermarked and not classified.

### 3.4 Notion masking
One `Redactor(own_name, own_emails)` per page event. Mask the page text **before** `clamp_item` (that
summary is itself a model call), then block text, goal text and existing item titles and descriptions. Do not
mask ids: a masked UUID would fail validation. Add the "copy tokens exactly" line, restore every string of the
result before saving, bump `notion-classification@2`. Not covered: the clarification chat and the chat agent.

### 3.5 Reprocessing
1. You share the old pages with the integration again in Notion.
2. A small script (`src/scripts/notion_reprocess.py`) lists the user's watermarks that have no block link,
   shows the count, and on your yes saves them to a file, deletes them and runs `reconcile_notion_for_user`.
   It is needed because unchanged blocks are skipped by timestamp.
3. Undo: the saved file restores the watermarks. Created tasks and goals carry `source=notion`.

**Cost.** `anthropic/claude-haiku-5.5` lists at $0.10 input / $0.50 output per million tokens (Claude docs,
2026-10 release; OpenRouter's invoice not checked). Allowing about 2,500 input and 500 output tokens a
block: 35 blocks is about 105,000 tokens, **under 2 US cents**; only the 12 with text should call the model
(under 1 cent). 500 blocks would be about 25 cents. Long pages add one low-tier summary each. These token
figures are estimates from extraction calls, not measured on Notion. The ledger will show $0 (issue 19).

**At the cap.** `LLM_DAILY_TOKEN_CAP` is 0 (off) here. If set and reached, processing stops and resumes on a
later check; nothing is lost.

## 4. The four logging services

| Service | What changes |
|---|---|
| Decision log | New lines: asked (tool name, awaiting) and answered (approved, refused, expired, always), ids and outcomes only. Delete/restore show as tools. `chat-agent@4`. Notion rows unchanged in shape |
| Redaction audit | New: a pass and a reinsertion row per Notion classification call (`source_type=notion`). Approvals and delete: not applicable, no masking there |
| PHI/PII access audit | New: one entry per item matched for delete or restore (`actor=chat_agent`). Notion already writes one per page read. Approvals read nothing new |
| LLM budget | Notion stops at the cap and retries; confirm resumes finish over the cap. Delete/restore add no new model calls beyond the agent turn. Reprocessing counts as `notion_classification` |

## 5. Proof

**Unit tests** (`backend/tests`): claim (double tap, both channels, expired, wrong user); confirm message
written and published; failure after claim; cap on resume; delete (0, 1, many, over 9, typed text, Always
refused, ids bound); restore; signed simhash round trip; rollback keeps later blocks going; watermark not
kept on failure; re-shared page; empty and ticked blocks skipped; Notion masked before the model and restored
after. Web: a vitest for the confirmation pills and the answered state.

**Crash reproduction on a real database.** Mocks hid these bugs. A script creates a scratch database on 5434,
migrates it, and runs reconcile with a fake Notion client over invented blocks (one with a high-bit
fingerprint, a to-do, a heading, a re-shared page). Before: errors and nothing created. After: items created,
no errors. Drop the scratch database afterwards.

**Real models, invented inputs, 3 runs each, before and after** (extend `src/scripts/eval_samples.py`):

| Input | After |
|---|---|
| "delete the gym task" with one gym task | delete question naming it |
| same with three gym tasks | list of three |
| "delete the dentist task" with none | says none |
| "mark the gym task done" | still completes |
| "bring it back" after a delete | offers that item (if the router sends it to the no-tools reply, fix the intake prompt) |
| Notion block with an invented name, phone and task | task created, real values restored, audit shows the pass |
| Notion journal line, shopping list, heading | nothing created |
| "finish the deck and email Ada Friday" | two tasks |

**Browser** (built-in browser, throwaway account, local stack on 5434/6380): ask for a task, see three
buttons, Yes creates it once; No creates nothing; double click; reload keeps the answered state; Always then a
second request runs without asking; delete one and several; "bring it back"; an expired question (age the row
in the database); light and dark, phone width.

**Telegram** was never tested and is not proven live here; unit tests only unless you link a test bot.

## 6. Slices (each committable, smallest first)

0. Baseline: eval cases and the crash reproduction, run on today's code.
1. Notion fingerprint and created-row fixes (A, C).
2. Notion rollback and re-shared page (B, E).
3. Watermark after success, stop at cap, skip empty and ticked blocks (D, F).
4. Notion masking.
5. Reprocess (needs you: share the pages; confirm the watermark delete).
6. Approvals: message, shared answer function, expiry, failure handling, logging (4, 20), browser check.
7. Delete and restore (8), after 6 because it asks through it.

No database migration is needed.

## 7. Out of scope
Rest of issue 17 (stuck unclear blocks; a clarification still needs Telegram); issue 10 (router sees only the
latest message), so typing "yes" still does not approve; 11, 14, 19; expiry for `ask_user` questions that are
not deletes; masking in chat or the clarification chat; permanent delete; a restore button in the web app;
live refresh of an open web page when a request is answered on Telegram; why the 14 pages were revoked.
