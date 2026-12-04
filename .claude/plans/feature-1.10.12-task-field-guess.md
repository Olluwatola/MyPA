# Feature 1.10.12 — Task-field-guess rebuild (engine #9)

**Spec:** `dumpbox/engine-review-fixes/engine-9-task-field-guess.md`
**Branch:** `feature/1.10.12-task-field-guess` off the engine-rebuild consolidation tip (`consolidate-1.10.9-to-11`, currently `274b6d1`) — it carries 1.10.11's briefing input-gathering, which this reuses, plus `load_preferences` (N-60, from 1.10.7) and 1.14's budget gateway. Migration/rebase coordination handled at merge, same as 1.10.11.
**Shared seam:** none new. `ai_decision_log.conversation_id` is already nullable (`b9f3d1a704e8`, landed with the consolidation) and this engine has no conversation, so it writes a null-conversation decision-log row — the seam it needs is already there.

---

## What this is

Today `task_field_guess.py` guesses `urgency`/`effort_level` from the bare task title+description+due_date — one cheap `medium` call, blanks only, sticky-respecting (`core/tasks/jobs.py::guess_task_fields`). Tola's engine-review call (2026-11-22) keeps it **one-shot and cheap** but turns it into a **contextual prioritization engine**: the guess sees the user's preferences, how they've rated before, their goals + goal health, and the surrounding deadline/calendar pile, and it returns a **short grounded reason** per rated field that the UI surfaces.

Three fixes from the spec: **(1)** full contextual prioritization, **(2)** grounded reason per rating, **(3)** prompt versioning + the stale `low`-tier docstring. Everything else in the 14-primitive walk is fine-as-is or N/A.

Kept **one-shot, no reflection** (Tola): many of these fire, they're low-stakes and trivially changed, so risk-to-cost favours one cheap call. Blast radius stays tiny — still writes only blank, non-sticky fields.

---

## §1 — Calls to confirm before building

1. **Tier stays `medium`.** The spec leaves tier a build-time call "leaning cheap", and floats local `low` now Ollama is wired. I'm keeping `medium` — the call now carries real context (preferences, goals, the task pile), so it's no longer the trivial two-field guess that a `low` model handles well, and `medium` is what every other context-gathering engine (briefing, synthesis) uses. The stale docstring (fix 3) gets corrected regardless. **Confirm, or force `low`?**

2. **"Past manual ratings" = the user's own sticky-flagged tasks — no new store.** The feedback loop (shared with N-60) reads the last N tasks where `urgency_manually_set` / `effort_level_manually_set` is true, showing title → the value the user chose. That *is* the record of how this user rates. No new table, no new write path. **Confirm** (the alternative — a dedicated ratings-feedback table — is scope we don't need; the signal already exists).

3. **Grounded reason is persisted, so it needs columns.** Fix 2 says the UI surfaces the reason on hover/task detail, so it must survive the job. Add two nullable text columns `urgency_reason` / `effort_level_reason` on `tasks`, written only when the guess fills that field. This is a **payload-shape addition** → `web/` openapi/types regen (like 1.10.11's `source_refs`, tracked as a frontend follow-up). **Confirm the two columns** (vs. the leaner but lossy option: reason logged to `ai_decision_log` only, never shown — which fails the fix's "UI surfaces it" requirement).

4. **Bounded like the briefing, reusing its gatherers.** Reuse `core/briefing/inputs.py`'s capped-list patterns for the priority context: open-tasks pile, goal activity, today/that-day calendar load. New `TaskFieldSettings` caps mirror `BriefingSettings`. **Confirm** the context set below is the right scope (not more).

5. **[proposed] Reason only for fields actually rated, and only when non-empty.** No reason string for a field the model left blank or that was already sticky. Keeps the column null unless there's something to show.

---

## Context the call will see (fix 1)

Gathered in code first (no tool-calling — same discipline as the briefing), each list capped with a cap-hit warning:

- **Preferences** — `load_preferences(db, user_id)` (already exists, `core/llm/context.py`, N-60's first/only consumer so far).
- **Past manual ratings** — last `TASK_FIELD_GUESS_MAX_RATING_SAMPLES` of the user's sticky-flagged tasks (title + chosen urgency/effort), newest first.
- **Goals + health** — reuse `load_open_goals` + the briefing's `_load_goal_activity` shape (done-recent, open-count, days-since-activity) so a task under an active-but-stalled important goal can inherit urgency.
- **The deadline pile** — the user's open tasks around the new task's due window (reuse `_load_open_tasks`), plus that day/week's calendar load (reuse `_load_todays_calendar`, widened to the due date's day when the task has one; no calendar read when it has no due date and isn't "today"-ish — don't pay for a Google call the guess can't use).

All of it assembled in a new `core/tasks/priority_inputs.py` (keeping `briefing/inputs.py` focused), reusing the briefing helpers rather than re-querying from scratch where the shapes match.

---

## Slices (read-along, verify each)

### Slice 1 — schema + migration + prompt version (no behaviour change yet)
- `TaskFieldGuess` gains `urgency_reason: str | None` / `effort_level_reason: str | None`.
- Migration: two nullable `urgency_reason` / `effort_level_reason` text columns on `tasks` (tip after consolidation; confirm head at build time).
- `TASK_FIELD_GUESS_PROMPT_VERSION = "task_field_guess@1"` constant (D-11), recorded on the decision-log row (not on task rows).
- Fix the stale `low`-tier/N-11 docstring.
- Round-trip the migration on real Postgres; ruff/mypy/pytest green.

### Slice 2 — priority context gatherer
- `core/tasks/priority_inputs.py`: `gather_task_priority_inputs(db, user, task)` → a frozen dataclass (preferences, past_ratings, goals+activity, deadline_pile, calendar_load), every list capped via new `TaskFieldSettings`, cap-hit warnings, ends with a commit (same "don't hold the txn open through the LLM call" rule as the briefing).
- Reuse `load_preferences`, `load_open_goals`, and the briefing's `_load_goal_activity` / `_load_open_tasks` / `_load_todays_calendar` (promote to non-underscore or import directly — they're already pure reads).
- Unit test the gatherer against a seeded set (caps hit, no-due-date skips calendar, sticky-rating sample).

### Slice 3 — rebuilt engine + wire the reason through
- `call_task_field_guess_llm` takes the gathered inputs, renders them into the user message, new versioned `SYSTEM_PROMPT` asking for urgency/effort **with a one-line grounded reason each**.
- `guess_task_fields` (jobs.py) gathers inputs before the call and writes `{field}` + `{field}_reason` together, still only for non-sticky blanks, still via the sticky-flag WHERE guard (the reason rides the same conditional update, so it can't land on a field the user meanwhile set by hand).
- One `ai_decision_log` row per completed guess (metadata only: fields rated, prompt version, tier — no task content). Four-logging-services check: decision-log = this; redaction/PHI-access = N/A (single-user own-data field guess); budget = 1.14 gateway already records the call. Access-audit: N/A (reads only this user's own tasks/goals/prefs — no cross-record or external fetch).
- Live Ollama smoke: a seeded task + a competing same-day deadline → the guess returns a reason citing the competition. ruff/mypy/pytest green.

### Frontend (follow-up, not this backend feature)
`web/` openapi.json + schema.d.ts regen for the two new task fields, and the hover/detail surface for the reason — tracked as a frontend item (same handling as 1.10.11's N-63 payload break).

---

## Reused / not rebuilt (laziness ledger)
- Preferences reader, goal loaders, briefing gatherers, the budget gateway, the decision-log writer, the sticky-flag conditional-update guard, the ARQ retry/backoff in `guess_task_fields` — all exist; this feature wires them together and adds the prioritization prompt + two columns.
- **No** new feedback table (call 2), **no** reflection pass (Tola), **no** tier change (call 1), **no** huge-context agent — one cheap call, bounded context.

## Risk
- Live DB migration + the Ollama priority smoke can't run until Docker is up (same N-58/N-61/N-63 class as the rest of the consolidation). The schema/context logic is verifiable on the unit suite; the real round-trip is owed with the others.
- Branch sits on the unpushed consolidation — if that tip moves (push decision) the branch rebases onto main cleanly (no overlap with the other rebuilds' files; this is the only engine touching `task_field_guess.py` / `tasks/jobs.py`).
