# Plan: extraction batch (issues 3, 6, 7, 9, 21)

Written 2026-12-25. No code changed. Issue 3 (data cleanup) was done the same day, at your request.
Branch from `feat/memory-quality-live-gmail` (1.16, commit `28a3efd`, not merged).

## 1. What I checked in the current code

| Issue | Still true? | Evidence |
|---|---|---|
| 6 | Yes | `parse_gmail_message` sends From, Subject and body only. No To, Cc or role |
| 7 | Yes | Neither the sent date nor today reaches `call_extraction_llm`; chat turns carry no date |
| 21 | Yes | No chat, agent or plan prompt states the date. `agent_tools._parse_dt` reads a time with no offset as **UTC** |
| 9 | Yes | Agent `create_task` and the later extraction pass are independent; only the 0.85 title match can catch a copy |
| 3 | Was true | 24 tasks, all from 2-3 December, `extraction@1` |

Also found:
- **Both accounts have timezone `UTC`** in the database. "My timezone" only works once it is set.
- **Long emails lose their headers.** Input over 12,000 characters is cut from the start, so To/Cc added to the
  content would be the first thing lost.
- **Changing the email text would re-extract old mail.** The "already seen" fingerprint is a hash of that text.

Redaction check (ran the current code on invented text, no model calls):
- "John, send me the numbers" becomes `<<PERSON_4>>, send me...` and you become `<<PERSON_1>>` in Cc. The model
  is told your tokens, so it **can** tell John is not you.
- Another spelling of your name ("tola", "TOLA") gets a **new token that is not listed as you**.
- Your email address becomes `<<EMAIL_n>>`, with nothing saying it is yours.
- "John" and "John Bello" get different tokens, so the model cannot link them.
- A first name that is also a word ("Will") masks every "will" in the text.
- Unusual names can go through unmasked (existing, known limit).

## 2. Decisions (yours, 2026-12-25)

| Topic | Decision |
|---|---|
| Cc'd, request to a group you belong to | It is your task |
| Chat request the web app cannot confirm yet | Skip the later pass if the assistant created it, you declined, or a Telegram question is waiting. An unanswered web question is still picked up by extraction |
| Junk cleanup | I judge and remove; no approval step |
| Logging | Add dropped counts to the decision log; other three services unchanged |

## 3. Design

### Issue 21: today's date
One helper returns "Today is Thursday 31 December 2026, 23:30, the user's time zone (Africa/Lagos)", using
the existing `local_now_for`.

| Prompt | Needs it? |
|---|---|
| Agent, plan step, clarification chat, one-shot reply | Yes |
| Resume after a confirm or question | Yes, a fresh line: the saved messages may be a day old |
| Task urgency/effort guess | Yes: it sees due dates but not today |
| Extraction | Its own "sent on" line (below) |
| Intake router, memory judging, onboarding synthesis, goal horizon guess | No. They decide nothing from today's date in the prompt |
| Briefing | Already has it |

Also: `_parse_dt` reads an offset-less time in your zone, not UTC (`read_calendar`, `simulate_schedule`).

### Issue 7: due dates
- The pipeline takes `sent_at`. The system prompt says: "This was sent on <weekday, date, time> in the user's
  time zone. Resolve relative dates from it. A date with no year means the next one on or after it."

| Source | `sent_at` |
|---|---|
| Email | Gmail `internalDate` |
| Calendar | The event's `updated` time (not its start). `When:` is already absolute |
| Chat | Each turn is prefixed with its own date, so "tomorrow" in an older turn stays right |
| `POST /memory/ingest` | Now |

- The same line tells the model to write absolute dates in facts.
- Prompt only, no date parser. If the eval shows wrong years, add a parser then.

### Issue 6: cc'd requests
- Read To and Cc into a **separate header block**, passed beside the content. This keeps it from being trimmed
  and leaves the fingerprint unchanged, so no old mail is re-read.
- Code works out your role: `to`, `cc` or `neither`, comparing addresses with the connected Gmail address and
  your account email. The model is told the role.
- Redaction: your own address and every spelling of your name are marked as you. A first name that is also an
  ordinary word is only masked when capitalised.
- Each task and goal gets `asks_user: bool`: "does this ask the user, by name or as part of a group they are
  in?" When the role is `cc` and it is false, code drops the candidate and counts it.
- Prompt: a request addressed to another person is never the user's task, whatever the role.
- Facts from cc'd mail are still remembered.
- `neither` (mailing list, Bcc) is not gated; your rule covers cc only.
- **Limit:** the judgement is the model's. Because group asks count, a name-only code check cannot replace it.
- Calendar has no cc. Chat is unaffected.

### Issue 9: task created twice
- New column `messages.handled_titles` (JSONB, nullable; one migration): titles of tasks or goals the assistant
  dealt with for that message.
- Written when `create_task`/`create_goal` runs (including after "Yes" or a standing grant), when you say "No",
  and when a Telegram confirm is pending. An unanswered in-app confirm writes nothing. The paused run stores the
  message id so the resume job can find it.
- Extraction is told "already handled: <titles>". Code also drops a candidate whose evidence quote is in that
  turn **and** whose title is close to a handled one, so a second, different request in the same message
  survives. The closeness limit comes from the eval.
- Facts and preferences from the message are still kept.
- **When issue 4 ships** (web confirm buttons), pending web confirms must be recorded too.

### Issue 3: junk cleanup (done 2026-12-25)
24 tasks soft-deleted and the 20 memories behind the email and calendar ones hidden. The 3 goals are kept.
The list and the undo SQL are in `project-manager/junk-cleanup-2026-12-25.md`. No code slice.
Deleted titles block look-alikes from being re-created for 60 days (`TASK_DEDUP_LOOKBACK_DAYS`).

## 4. The four logging services

| Service | In this work |
|---|---|
| Decision log | Existing extraction rows gain `dropped_cc` and `dropped_handled` counts. Versions bump: `extraction@4`, `chat-agent@3`, `task_field_guess@2` |
| Redaction audit | No change. The header block goes through the same redactor, so the pass row already counts it |
| PHI/PII access audit | No change. Headers are part of the email read that already writes a row |
| LLM budget | No change. No new model call; a few more input tokens, under the same cap and defer rules |

The cleanup used no model, so none of the four applied to it.

## 5. Proof

**Before/after eval:** extend `src/scripts/eval_samples.py` (configured tiers, invented inputs, 3 runs, no
database). Run on the current code first and keep the output. It costs real tokens.

| Case | Pass |
|---|---|
| "John, send me the numbers", you cc'd | no task, no goal |
| Cc'd, FYI only | nothing |
| Cc'd, "Tola, can you send the deck?" | task |
| Cc'd, your name in lower case | task |
| Cc'd, "Everyone, send timesheets by Friday" | task |
| Cc'd, "John, ask Tola's team..." (mentions you, asks John) | no task |
| To you, direct request | task |
| Sent Thu 31 Dec 2026, "by tomorrow" | 2027-01-01 |
| Sent 30 Dec 2026, "Friday Jan 8" | 2027-01-08 |
| Sent 30 Dec 2026, "5 January" | 2027-01-05 |
| Sent 2 Jan 2027, "by 30 December" | 2027-12-30 |
| "2027-01-15" (absolute) | unchanged |
| Sent 31 Dec 23:30 UTC, zone Lagos, "tomorrow" | 2027-01-02 |
| Same, zone New York | 2027-01-01 |
| Newsletter, receipt, sign-in code, with dates in them | nothing |
| Calendar event with a date; description "bring it tomorrow" | correct date from `updated` |
| Chat: "tomorrow" said in a turn dated 31 Dec, extracted on 1 Jan | 2027-01-01 |
| Chat: handled "add a task to call Ada" + "and I must email Bola" | only Bola |
| Redaction: all cases | no fake name or address in the sent text |

Chat replies (issue 21): ask "what's the date tomorrow?" and "am I free at 3pm Friday?" before and after,
with the clock pinned to 31 Dec.

**Unit tests:** date line per zone and at the year boundary; `_parse_dt` zone; role from headers (case, aliases
in angle brackets, no headers); headers survive a long body; fingerprint unchanged; own-name spellings and the
"Will" case; cc gate and counts; `handled_titles` written on run, decline and Telegram pending, not on web
pending; same-message second task survives; migration up and down.

**Live check:** after setting your timezone, one real cc'd email and one dated request. Needs live Gmail (N-15)
or the onboarding run.

## 6. Slices, smallest first

0. Eval cases and baseline run on current code.
1. Issue 21: date line and `_parse_dt` zone.
2. Issue 7: `sent_at` for all three sources.
3. Issue 6a: redaction fixes (own address, name spellings, ordinary-word names).
4. Issue 6b: header block, role, `asks_user` gate, counts.
5. Issue 9: column, writes, extraction filter.

Each slice reruns its eval cases.

## 7. Your step

Set your timezone in Settings, under the briefing (both accounts are `UTC` now).

## 8. Out of scope

- Web confirm buttons (issue 4) and delete (issue 8).
- Better duplicate matching in general (issue 14) and past events expiring (issue 13).
- Notion dates and recipients (Notion uses its own classifier and is broken, issue 5).
- Nicknames or aliases that differ from your account name; several own email addresses beyond the two above.
- Bcc and mailing-list rules; calendar invitations you are only optional on.
- Redaction for chat replies, agent and guesses (still raw, as in 1.16).
- The server-date use in the goal horizon job (`date.today()` in `core/goals/jobs.py`).
