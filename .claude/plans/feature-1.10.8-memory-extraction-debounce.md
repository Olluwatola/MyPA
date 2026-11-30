# Feature 1.10.8 — Memory-Extraction Rebuild (per-conversation inactivity debounce + engine-1 close-out)

- **Branch:** `feature/1.10.8-memory-extraction-debounce` (already cut off `main` @ `c59c273`, contains 1.10.7 + 1.14)
- **Date:** 2026-11-30
- **Spec source:** N-57 (extraction-cadence redesign) + `dumpbox/engine-review-fixes/engine-1-extraction.md`
- **Scope settled with Tola (2026-11-30, interrupts):** full scope — debounce **+ all four leftover engine-1 fixes**; **5 min idle, cap 30 msgs / 60 min**; **any turn (user or assistant) resets the idle timer**.

---

## §1 — What this is

Today every chat turn runs memory extraction **inline and synchronously** — one `high`-tier LLM call per
message, right in the Telegram turn flow ([telegram/jobs.py:108](../../backend/src/app/core/telegram/jobs.py#L108)).
That's expensive and redundant (a 6-message burst = 6 extraction calls over near-identical context).

1.10.8 replaces it with **one debounced extraction per conversation**: after the chat goes quiet (or a cap
is hit), a single batch call extracts the new user turns. It also closes the remaining engine-1 review
fixes that 1.14/1.10.7 didn't already cover.

**Already built (not here):** the token ledger (extraction's `complete()` already records usage through
1.14's gateway) and `ai_decision_log` + agent prompt versioning (1.10.7 slice 9).

---

## §2 — The debounce (N-57 core)

### Watermark
Add **`extracted_through_seq`** (nullable bigint) to the `conversation` table — the seq of the last user
turn already extracted. This mirrors the existing `summary_through_seq` watermark 1.10.7 added for the
context summary, so it's a known pattern, not a new one. (Supersedes N-57's "per-message `extracted_at`"
— a conversation-level cursor is less schema and matches `summary_through_seq`; logged as a decision.)

### The batch extraction job
`run_conversation_extraction(ctx, conversation_id)` (new, `core/memory/extraction_jobs.py`):
1. Load user turns with `role='user'`, `type='text'`, `seq > extracted_through_seq`, ordered by seq.
   (Only **user** turns — extraction pulls the *user's own* commitments; assistant text carries none.)
2. If none → return.
3. **Cap / idle gate** (below). If not yet time → **re-defer itself** and return without extracting.
4. Concatenate the new user turns into one input, run `run_memory_extraction_pipeline(source_type=
   "conversation", …)` **once** (not once per turn — the efficiency win), then set
   `extracted_through_seq` to the latest turn's seq.

### Self-re-deferring timer (the debounce)
- On **every** stored turn, `process_telegram_message` enqueues the job with a deterministic
  `_job_id=f"extract:{conversation_id}"` and `_defer_by=CHAT_EXTRACTION_IDLE_SECONDS` (300). ARQ's
  `_job_id` dedup means repeated enqueues while one is pending collapse to a single scheduled run.
- When the job fires it checks, using `conversation.last_activity_at` (1.10.5 bumps it on **every** turn —
  so "any turn resets the timer" is free):
  - **Cap hit** — ≥ `CHAT_EXTRACTION_MAX_MESSAGES` (30) unextracted user turns, **or** the oldest
    unextracted user turn is ≥ `CHAT_EXTRACTION_MAX_SESSION_SECONDS` (3600) old → **extract now** (a
    non-stop chat still gets extracted).
  - **Idle** — `now − last_activity_at ≥ idle window` → **extract now**.
  - **Still active, cap not hit** → **re-defer** (re-enqueue self, same `_job_id`, `_defer_by` idle) and
    return.
- The inline per-turn extraction at `telegram/jobs.py:108` is **removed** (its `try/except` and comment go).

### Crash backstop (cron)
`sweep_stale_conversation_extractions` (cron, every ~15 min): finds conversations with unextracted user
turns whose `last_activity_at` is older than the idle window and enqueues the job for each — catches
conversations whose in-flight timer was lost to a worker crash/restart. Deterministic `_job_id` dedups
against any still-pending timer.

### ⚠️ Build risk to resolve in slice 2 (ARQ re-enqueue semantics)
ARQ keeps a finished job's result for `keep_result` seconds, which can **block re-enqueuing the same
`_job_id`** during that window — exactly what the self-re-defer and the backstop need. Verify ARQ's actual
behaviour and pick the mechanism that works: `keep_result=0` on this job, an abort-then-enqueue, or a
rolling `_job_id` suffix. The briefing code already hit this ("the hour ARQ keeps its result",
`schedule.py`) — reuse whatever it settled on. **Prove it with a live Redis/ARQ smoke**, not mocks.

### New config (`CHATSettings` / existing chat settings group)
`CHAT_EXTRACTION_IDLE_SECONDS=300`, `CHAT_EXTRACTION_MAX_MESSAGES=30`,
`CHAT_EXTRACTION_MAX_SESSION_SECONDS=3600`, `CHAT_EXTRACTION_SWEEP_... ` cron cadence.

---

## §3 — Engine-1 close-out fixes (all four, per Tola)

1. **Trim-to-fit (N-52, fix 1).** New `EXTRACTION_MAX_INPUT_CHARS`; trim `content` from the start to the
   limit inside `run_memory_extraction_pipeline` before the call; log when a trim happens. One call, as now.
2. **Operational logging (fix 3).** structlog lines in `extraction.py`: ran, `source_type`, input size,
   token usage (from the result), candidates found/promoted, success/failure. No DB change.
3. **Prompt/procedure versioning (fix 7, D-11).** `EXTRACTION_PROMPT_VERSION` constant beside `SYSTEM_PROMPT`;
   store it on each `memory_extraction_record` (new nullable column + migration) **and** on the engine's
   `ai_decision_log` row (§4), so every stored extraction traces to the exact prompt that produced it.
4. **PHI/PII access audit — `ai_access_audit` (fix 5).** New metadata-only table (actor engine, `user_id`,
   source type + id, purpose; **never content**) written from the extraction pipeline. Plain append rows,
   no hash-chain (locked default). Pairs with the existing `ai_decision_log`, which extraction also starts
   writing to here (§4).

**Deliberately NOT in 1.10.8** (named, not skipped): **fix 2 (HTML→text email)** lives in the Gmail
ingestion path (`integrations/gmail.py`), orthogonal to conversation extraction — do it with email work;
**fix 6 (eval sample runner)** is a standalone dev script, doable anytime. Both are small; pull them in if
you'd rather. (So this closes the *extraction-engine* fixes; these two are an email bug + tooling.)

---

## §4 — The four logging services (CLAUDE.md mandate)

Addressed for the extraction engine, not skipped:
1. **Decision log (`ai_decision_log`)** — EXISTS (1.10.7). 1.10.8 **wires extraction to write a row** per
   run: engine label, user, tier/model, outcome counts (candidates found/promoted, goal-links), prompt
   version. Reuse 1.10.7's writer.
2. **Redaction audit** — **N/A.** Extraction has no de-identification step → nothing to audit. (Named.)
3. **PHI/PII access audit (`ai_access_audit`)** — **built here** (§3.4): who/what the AI read.
4. **LLM budget** — handled: extraction's `complete()` already records per-call tokens/cost via 1.14's
   gateway; the refuse-at-cap gate is 1.11. Nothing new here beyond confirming the debounced call still
   flows through the gateway (it does — same `run_memory_extraction_pipeline`).

So the full scope completes all four logging services for the extraction engine — the clean close-out.

---

## §5 — Slices (read-along; each: ruff + mypy@12 baseline + full pytest + a live check)

1. **Watermark + batch extraction (no cadence change).** `extracted_through_seq` migration; the
   `run_conversation_extraction` job that batch-extracts user turns since the watermark in **one** call and
   advances it. Unit-tested against a mocked pipeline. Inline per-turn call still in place — nothing wired.
2. **Debounce cadence.** Self-re-deferring timer (idle + cap), enqueue on each turn, **remove** the inline
   extraction from `process_telegram_message`, add the backstop cron + config. **Live ARQ/Redis smoke**:
   a burst of messages → exactly one extraction after the idle window; a 30+ burst → a capped extraction
   mid-chat; resolve the §2 re-enqueue risk here.
3. **Extraction hardening.** Trim-to-fit (`EXTRACTION_MAX_INPUT_CHARS`) + operational logging +
   `EXTRACTION_PROMPT_VERSION` (constant + `memory_extraction_record` column/migration + on the decision-log
   row). Live: a long input is trimmed; a run logs tokens/counts.
4. **Audit close-out.** `ai_access_audit` table/model/migration; extraction writes both an `ai_decision_log`
   row and an `ai_access_audit` row per run (metadata only). Live: a real extraction leaves one row in each,
   with no content.

(Slices 3 and 4 could merge; kept apart for reviewability.)

---

## §6 — Risks / notes

- **ARQ re-enqueue (§2)** is the one real unknown — resolved in slice 2 with a live smoke, mirroring the
  briefing job's existing handling.
- **`run_memory_extraction_pipeline` signature** is shared by the email/calendar/onboarding/manual paths —
  the trim + logging + audit changes are additive and must not break those callers (they're covered by the
  existing tests; the batch-conversation caller is the only new one).
- **`source_type="conversation"`** already exists (it's what the inline call passes today), so the dedup
  and record shapes are unchanged — only *when* and *how many turns per call* change.
- **Live DB smoke of 1.14** is still outstanding from the previous session (Docker was down); worth running
  in the same environment once it's up, since 1.10.8 also adds migrations on the same chain.
