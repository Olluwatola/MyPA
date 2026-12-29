# 1.23 Notion questions: one daily list, answered correctly (issue 65)

Status: PLANNED 2026-12-29, not built. Branch: a new one from `feat/issues-24-30`.

## Problems (from code and the live run)

1. **Answers can land on the wrong block.** `_run_clarification_reply` and the Notion tools use
   `get_oldest_pending_clarification`, whichever chat the reply is in. With 14 pending, replying to the
   newest question links the oldest block. Read in code, not reproduced live.
2. **Too many.** One chat and one Telegram message per block, up to 7 a day
   (`NOTION_DAILY_QUESTION_LIMIT`, decided 1.20). 14 are pending after two days.
3. **Wording.** The message quotes `clarification_summary`, the model's reasoning, not the line.
4. **No way out.** The only settling tool links to a goal. "Not a task" or "make it a task" leaves the
   block pending forever.

## Design

- **One list a day.** One `clarification` chat and one Telegram message with up to 7 numbered lines.
  A new list is sent only when the previous one has no pending block, or is 7 days old (its blocks are
  then released).
- **Plain wording.** Each line is the block's own text (cut at 80 characters) and its page title,
  fetched from Notion when the list is posted, not stored. A deleted block is dropped from the queue.
  "Which goals do these belong to? Reply like: 1 Redis, 2 new task, 3 skip."
- **Right block.** All blocks in a list are stamped `clarification_requested_at = conversation.created_at`
  (already how one question works, so no migration). Pending blocks are read by that stamp, in a stable
  order (`id`), and numbered.
- **Three answers.** One tool, `settle_notion_block(number, action, goal_query?)`, with action
  `goal`, `task` or `skip`. It replaces `link_notion_block_to_goal`. `task` creates the task with the
  block link. `skip` clears the pending stamp; the block is asked again only if it changes.
  The reply agent only sees blocks of its own chat.
- **The 14 already pending.** Delete their chats (the existing delete releases the blocks), then queue
  those blocks again so they come back as lists.

## Files

- `core/notion/clarification.py`: build and post the list; lookup by chat instead of oldest.
- `core/llm/agent_notion_tools.py`: read all of this chat's blocks; `settle_notion_block`.
- `core/llm/chat.py`: `_run_clarification_reply` passes the chat; prompt covers numbered answers.
- `core/chat/deletion.py`: releasing by stamp already covers a whole list; add a test.
- `core/realtime/stream.py`: step label.
- `src/scripts/notion_requeue.py`: one-off for the 14, shows the count and asks first.

## Four logging services

| Service | Plan |
|---|---|
| Decision log | Tool calls are already logged with the agent turn. Add one `ai_decision_log` row per posted list (block ids, count). |
| Redaction audit | Not applicable: posting the list calls no model, and clarification chat stays unmasked (1.19 decision, N-73). |
| Access audit | Add one `ai_access_audit` row per block fetched for a list. Check during the build that the read tool writes one too. |
| LLM budget | Posting costs nothing. Replies are normal chat turns, with the existing behaviour at the cap (limit message). |

## Proof

- Tests: two pending lists, a reply in the second settles the second; each of the three actions;
  no new list while one is pending; 7-day release; deleted block dropped; chat delete releases the list.
- Real model, invented blocks: "1 Redis, 2 new task, 3 skip" settles all three correctly; an unrelated
  question ("what's overdue?") settles nothing.
- Live: browser check of the list and one reply in Telegram.

## Slices

1. Lookup by chat (fixes wrong-block answers).
2. `settle_notion_block` with goal / task / skip.
3. Daily list, wording, audit rows, 7-day release.
4. Requeue the 14.

## Out of scope

Changing what counts as unclear (the classification prompt), and Notion webhooks.
