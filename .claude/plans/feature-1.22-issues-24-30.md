# 1.22: issues 24-30

Plan only, written 2026-12-28. No code changed. Awaiting sign-off.

**Before building**
- 1.21 is uncommitted on `feat/issues-19-22-23` (with a migration and regenerated `openapi.json`/`schema.d.ts`). Commit it first, then branch from it. 1.22 adds a migration on top of `e7a4c1d95b20`.
- MyPA's database is on port **5434**. `backend/src/.env` says 5432, which belongs to another project: never use it. Every command sets `POSTGRES_PORT=5434`.
- `mypa-db` is at revision `c3a8f1d6b940`: the 1.20 (`d5e2a9b7c136`) and 1.21 (`e7a4c1d95b20`) migrations are **not applied**, so the current code cannot read a user row there (`column users.awake_start does not exist`). Dump the database, then `alembic upgrade head`, before any live check.

## 1. Re-check

| # | State | Found |
|---|---|---|
| 24 | Open | Reproduced: `TypeError: __init__() got an unexpected keyword argument 'name'` |
| 25 | Open | Same gap on `DELETE /integrations/notion` (not in the issue) |
| 26 | Partly | Local `.env` is narrowed to `http://localhost:3000`; the code default is still `["*"]` with `allow_credentials=True` |
| 27 | Open | No reset, no outbound email, no rate limit on login |
| 28 | Open | 240s per attempt, 4 attempts: one hung call can take 962s today |
| 29 | Open | Reproduced: 8 of 8 full runs failed |
| 30 | Partly | See section 8 |

## 2. Decisions (2026-12-28)

| Topic | Decision |
|---|---|
| Reset email | SMTP (stdlib). No SMTP set, local only: link printed to the log |
| CORS | No allowed origins in any deployed environment |
| Google-only account asks for reset | Email saying "use Google" |
| Sessions | Reset signs out everything; Settings password change signs out other devices |
| Retries on a chat timeout | **Keep 3** |
| Whole-reply cap | None; 60s is per call |
| Timeout record | One `ai_decision_log` row, ids only. Daily cap unchanged |
| Reset record | App log, user id only, never email or token |

## 3. Issue 24: superuser script
**Root cause:** `users.name` was split into `first_name`/`last_name` on 2026-09-07; `scripts/create_first_superuser.py` was not updated, and nothing runs or tests it.
**Fix:** `first_name=settings.ADMIN_NAME`.
**Proof:** a test calls `create_first_user` with a mock session and the real `User` class (fails today); then run the script twice against 5434 (creates, then "already exists").

## 4. Issue 25: disconnect response
Add `response_model` and `status_code=200` to both disconnect routes (Google, and Notion, which I added). Same body `{"status": "disconnected"}`. Regenerate the OpenAPI files.
**Proof:** existing disconnect tests pass; schema shows the model.

## 5. Issue 26: CORS
The browser only talks to the web server, which forwards `/api/*` (the live stream has its own route). Google and Notion redirects are page navigations; webhooks are server to server. Neither uses CORS.

| Environment | Origins needed |
|---|---|
| local | none (`.env` may keep `http://localhost:3000`) |
| staging | none |
| production | none |

**Fix:** default `CORS_ORIGINS = []`; startup fails if it contains `*` outside local.
**Proof:** tests: preflight from another origin gets no `access-control-allow-origin`; `*` with production refuses to start.

## 6. Issue 28: 60s chat timeout

### Every model call a chat reply makes
| Call | Where | Model tier |
|---|---|---|
| Route the message (intake) | `llm/chat.py` | low, up to 3 tries on bad format |
| Summarise old turns / long items | `llm/context.py` | low |
| Simple reply | `llm/conversation.py` | medium, up to 3 tries when a briefing waits |
| Plan | `llm/chat.py` | high, up to 3 tries |
| Agent loop + final answer | `llm/agent.py` | medium, up to 6 or 10 steps + 1 |
| Approval resume, answered question | `resume_agent_run`, `resume_agent_ask` | same loop |
| Typed briefing pick: is it a rule? | `briefing/corrections.py` (Telegram reply) | low |
| Follow-up after a tapped pick | `send_briefing_follow_up` | counted as chat |

Typed yes/no and web button answers call no model in the request. Agent tools call no model.

### How
- A context flag, set in those five jobs (`run_chat_reply`, `process_telegram_message`, `resume_agent_run`, `resume_agent_ask`, `send_briefing_follow_up`), makes `LlmService.complete` use `LLM_CHAT_TIMEOUT_SECONDS=60`; everything else `LLM_TIMEOUT_SECONDS=240`. One place, so retries, summaries and new calls are covered.
- Both providers wrap each attempt in `asyncio.timeout` and raise `httpx.ReadTimeout`. httpx's own read timeout is per chunk, not a total. The Anthropic provider is hard-coded to 60s for background jobs too; this gives them 240s.
- Fix the `http_retry.py` comment: a read timeout **did** reach the provider and may be billed.

### Worst case with 3 retries kept
| | Today | After |
|---|---|---|
| One hung call | 962s | 242s |
| Charges for that call | up to 4 | up to 4 |
| Whole reply | job limit | job limit, 600s |

One hang followed by a good retry is about 60s plus the normal call. All four attempts must hang for a timeout message. Money is small (a 4-times-billed agent call is well under $0.01), but those tokens are not counted toward the daily cap.

### What the user sees
Today: web shows the generic failure; **Telegram shows nothing**; a failed answered-question resume shows nothing and leaves the run stuck; a job hitting its ARQ limit shows nothing anywhere.
After, on all paths: "Sorry, that took too long. If you asked me to change something, check before asking again." (An action may already have run.) Other errors keep the current message.
- Telegram and `resume_agent_ask` catch and reply, like `run_chat_reply`.
- The three resume/Telegram jobs get `timeout=600` (now 300). Each job wraps the reply in `asyncio.timeout(570)` so hitting the job limit still sends the message. This is the existing limit made visible, not a new cap.
- Web thinking dots give up at 240s today; raise to 600s.
- Briefing follow-up keeps its existing fallback text.

**Proof:** tests with a fake transport that hangs (timeout setting patched small): 4 attempts, the message on web, Telegram and both resumes, one log row; a background call still gets 240s. No live model call needed.

## 7. Issue 29: flaky web tests
### Runs (215 tests, 12 logical CPUs)
| Run | Result |
|---|---|
| Default, 8 times | All 8 failed: 4 to 61 failures, 115-368s (the 8th ran only 114 tests) |
| 4 workers, 3 times | 5, 26, 3 failures. The second and third overlapped other test runs of mine |
| One file at a time, once | **215 of 215 passed**, 422s, slowest test 3.8s |
| `tasks-view` alone | 20 of 20, slowest 2.2s |
| `chat-feed` alone, 5 times | 4 passed; "New message" failed once |

The machine was slow that day (the suite took about 40s when N-47 was logged, and another project's dev servers were running), so the counts are higher than usual. The causes are the same.

### Cause A: heavy tests starved of CPU (nearly all failures)
Messages: `Test timed out in 5000ms`, or "Unable to find …" from `findBy`/`waitFor`, whose limit is 1s. These tests take 1.5-3.8s with nothing else running, so a busy machine pushes them over.

| File | Tests seen failing |
|---|---|
| `tasks-view` | create with "Let MyPA suggest" (most often), filter by status/source/urgency, edit sends changed fields, create clears filters, urgency options, grouping by due date, and about 8 more once or twice |
| `goals-view` | create sends null, linked tasks, delete asks first, and about 12 more once or twice |
| `login page` | 401 inline, offline message, `next` handling, signup errors |
| settings sections | account password and delete, briefing, integrations, privacy, notifications, goal synthesis |
| `chat-view`, `onboarding-wizard`, `chat-feed` (older page, grouping), `task-calendar` | once to three times each |

**Not proven:** why each test body is slow. My guess is `userEvent`'s per-keystroke work and `getByRole` over large Radix screens. Profile the three worst first.

**Fix, in order, measuring after each** (no retries, no longer timeouts):
1. `userEvent.setup({ delay: null })` in the shared render helper.
2. Cheaper queries in the slow tests (`getByRole` is the usual cost).
3. Cap `maxWorkers` in `vitest.config.mts`, so there is less competition for the CPU.

If it still fails after these, I come back to you rather than raise a timeout.

### Cause B: "New message" pill, a race in the test
Fails alone too. The feed calls `scrollToEnd` on load, and `@tanstack/virtual-core` keeps re-applying it over the next animation frames. The test moves the scroll position to the top straight away; if that is still pending, it scrolls back to the end, so no pill appears. Read from the library code, **not yet proven**.
**Fix:** wait for those frames (that exact event, not a time limit) before moving the scroll. Prove it by first forcing the failure.

### Possibly separate
Seen once or twice each, not diagnosed one by one: goal synthesis "renders nothing", auth provider "boots offline", goal horizon "suggesting" clears, "No tasks linked yet", `chat-view` optimistic send and "Gmail disconnected". All use the 1s limit, so most likely cause A. Any that still fails after A and B is diagnosed on its own.

### Proof
20 full default runs in a row with no failures, the machine otherwise idle, plus 5 with the backend running. `chat-feed` 50 times alone.

## 8. Issue 30: OpenRouter live check

Tiers now: high `anthropic/claude-haiku-5.5`, medium and low `openai/gpt-5-nano`. Gemma is no longer used.

| Call type / path | Run successfully? | Evidence |
|---|---|---|
| Briefing compose (high) | Yes | ledger, 13 Dec |
| Extraction (high) | Yes | ledger, evals |
| Chat intake (low), simple reply (medium) | Yes | ledger, evals |
| Agent with tool calls (medium) | Yes | ledger, evals |
| Memory judge, duplicate judge | Yes | evals 1.16-1.20 |
| Notion block classification (high) | Yes, invented blocks | eval 1.19, 24 Dec test |
| Briefing-rule classification, goal synthesis, urgency and horizon guesses | Yes, invented input | eval script, 24 Dec test |
| Plan step (high) | Not shown | |
| Old-turn summary (low) | Not shown | |
| Briefing follow-up, self-check | No | "not tested" 24 Dec |
| Notion first extraction, clarification chat | No | |
| Typed briefing pick, Telegram, web app end to end, onboarding end to end | No (web/Telegram partly, 13 Dec) | |

Evals skip the usage ledger, so "Yes (evals)" means the call returned a usable answer, not that cost was recorded.

**How to check the rest** (after slice 6, invented test account, ledger on, port 5434):
1. Web chat: a multi-step request (plan + agent), then a long chat (summary).
2. Make a briefing with "Send now" or the job, tap an option (follow-up), type a pick.
3. Connect a test Notion workspace (first extraction, clarification). Needs you.
4. Onboarding with a test Google account. Needs you.
5. Telegram: one message, one approval. Needs you.
6. Check each call type appears in `llm_usage` with cost above $0; compare one with OpenRouter's activity page (N-84).

**Cost:** about 30 calls, under $0.05 (haiku $0.10/$0.50, nano $0.05/$0.40 per million tokens). Set a $0.25 limit on the key. Also, yours to set: OpenRouter's no-training/no-retention setting before real data (N-70).

## 9. Issue 27: password reset

**Request** `POST /api/v1/password-reset/request {email}` → always 202, same body.
- Always queues one job (user id, or empty when unknown), so timing and replies don't differ. The job args and logs never hold the email or token.
- Rate limit in Redis, same pattern as `telegram/rate_limit.py`: 3 per email per hour (hashed key), 100 per hour overall; over the limit still returns 202 and sends nothing. No per-IP limit: the web proxy hides the address.
- Job: password account gets a link; Google-only gets "use Google".

**Token:** 32 random bytes. Redis `pwreset:<sha256>` → user id and issue time, 30 minutes. Used with `GETDEL` (single use). A token issued before the last password change is refused. No new table; a Redis restart only means asking again.
**Link:** `{FRONTEND_URL}/reset-password#token=…` (after `#`, so it stays out of server logs).

**Confirm** `POST /api/v1/password-reset/confirm {token, new_password}` → 204; bad, used or expired → one 400 message. Limited to 20 per minute overall. Password rule as registration (min 8).

**Ending sessions**
- Migration: `users.password_changed_at`, nullable. Tokens gain `iat`; `verify_token` refuses older ones (every route, refresh, stream connect).
- An open live stream re-checks at each 15s keep-alive and closes.
- Settings change sets the same field and a new refresh cookie, so this device recovers through the normal 401→refresh.
- Telegram, Google and Notion links stay.

**Screens:** "Forgot password?" on sign in; request page ("If that email has an account, we sent a message"); reset page (new password, expired-link state with "send a new one", then sign in). The reset page must work while signed in, so it sits outside the sign-in gate.

**Settings:** `SMTP_HOST/PORT/USER/PASSWORD/FROM`; production refuses to start without them.

**Proof**
- Tests: same reply for known/unknown/Google; used, expired and older tokens refused; rate limit; old access and refresh tokens dead after reset; Settings change keeps the current device; no email or token in logs.
- Browser check on 5434 with the log-printed link: ask, open, set, old tab signed out, new password works, link reused is refused; phone width.
- One real send through your Gmail app password (you put it in `.env`; it sends one email to you).

## 10. Logging services

| Fix | Decision log | Redaction audit | PHI/PII access audit | LLM budget |
|---|---|---|---|---|
| 24, 25, 26, 29 | No: no model, no personal data read | No | No | No |
| 27 | No: no AI | No: nothing sent to a model | No: the AI reads nothing. App log, ids only | No |
| 28 | Timeout row | Unchanged: pass is logged before the call | Unchanged: no new reads | Timed-out calls not counted (your choice) |
| 30 | Normal rows | Normal | Normal | Ledger on; under $0.05 |

## 11. Slices, smallest first
1. 25: two disconnect routes.
2. 24: superuser script.
3. 26: CORS default and guard.
4. 29: flaky tests.
5. 27a: sessions (`password_changed_at`, `iat`, Settings change).
6. 28: chat timeout and failure messages.
7. 27b: reset backend and email.
8. 27c: web screens, browser check.
9. 30: live check (no code unless it finds a bug).

## 12. Chosen by me, say if not
Notion disconnect included; 30-minute link; 3/email/hour; the timeout wording; briefing follow-up counted as chat.

## Out of scope
- Rate limit on login; `/register` says "Email is already registered", so sign-up still reveals whether an account exists.
- Telegram's per-chat lock lasts 30s, shorter than a slow reply, so two quick messages can run together.
- The default `ADMIN_PASSWORD` in config.
- Gemini reasoning cap (old N-68 fix); email verification; a whole-reply time limit.
