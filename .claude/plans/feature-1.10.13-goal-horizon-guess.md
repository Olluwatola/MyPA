# Feature 1.10.13 — Goal-horizon-guess rebuild (engine #10)

**Spec:** `dumpbox/engine-review-fixes/engine-10-goal-horizon-guess.md` — the last of the 10 engines.
**Branch:** `feature/1.10.13-goal-horizon-guess` off the engine-rebuild consolidation tip (`consolidate-1.10.9-to-11`, currently `274b6d1`) — carries `load_preferences` (N-60) and 1.14's budget gateway. Migration/rebase coordination handled at merge, same as the sibling rebuilds.
**Parallel with 1.10.12:** yes. Disjoint files (goal side vs task side); only read-only shared helpers (`load_preferences`, `load_open_goals`). **One coordination point:** this feature's migration and 1.10.12's both branch off the same consolidation tip → **two alembic heads**, reconciled at merge (chain one onto the other, or a merge revision) — the same pattern the 1.10.9/1.10.10/1.10.11 batch already handled.
**Shared seam:** none new. `ai_decision_log.conversation_id` is already nullable (`b9f3d1a704e8`, in the consolidation); this engine has no conversation, so it writes a null-conversation decision-log row.

---

## What this is

Today `goal_horizon_guess.py` guesses `horizon` (short_term / long_term) from the bare goal title+description+target_date — one cheap `medium` call, blank-only, guarded by `horizon is None` (`core/goals/jobs.py::guess_goal_horizon`). Tola's engine-review call (2026-11-22) keeps it **one-shot, cheap, `medium`** but enriches it into a **horizon-matrix engine**, parallel to #9's priority matrix.

Three fixes: **(1)** horizon matrix (bounded context), **(2)** grounded reason per guess, **(3)** prompt versioning + the stale `low`-tier docstring. Plus one cheap structural win the spec calls out: **a decisive `target_date` short-circuits the LLM entirely**.

Kept **one-shot, no reflection, `medium`** (Tola) — same cost stance as #9. Blast radius stays tiny: writes only a blank horizon.

This is the structural twin of 1.10.12. The engine-10 spec notes a possible shared "contextual field-guess" base — **not built here** (two consumers, YAGNI; extract later only if a third field-guess appears). The two features are built standalone and symmetric so that base is a clean later extraction if ever wanted.

---

## §1 — Calls to confirm before building

1. **Tier stays `medium`.** Same as 1.10.12 and as the spec's explicit "kept `medium`, not local `low`". The stale `low`-tier/N-11 docstring (fix 3) gets corrected regardless. **Confirm.**

2. **`target_date` short-circuit — skip the LLM when the date is decisive.** Spec fix-1 bullet 1 makes `target_date` "the strongest signal; a clear date can short-circuit the call". Proposal: in the job, before any LLM call, if `target_date` is set, derive horizon in code — within `GOAL_HORIZON_SHORT_TERM_MONTHS` (default 4) → short_term, else long_term — with a fixed reason ("short_term — due within ~4 months"), no model call, no token spend. Only a **missing** target_date (or a borderline window, if we want one) reaches the model. **Confirm the threshold + that a set target_date never calls the LLM** (the leaner, cheaper path; the alternative is always-call-with-date-as-context, which costs tokens for a decision the date already makes).

3. **"Past manual horizon choices" = the user's open goals + their horizons — no new flag, no new store.** Unlike tasks (which have `urgency_manually_set` / `effort_level_manually_set`), goals have **no `horizon_manually_set` flag** — the guard is `horizon is None`. For horizon, the field *is* the choice, so the user's other goals-with-horizons already encode "their own sense of short vs long" (spec bullet 2) and double as the feedback loop (bullet 3). Reuse `load_open_goals` (already returns `horizon`). **Caveat, stated not hidden:** without a flag an AI-guessed horizon is indistinguishable from a user-set one, so the guess can feed on its own past guesses. Recommendation: **accept the caveat, no flag** (lazy, symmetric with 1.10.12's "use the signal that already exists"). The clean-separation alternative — add `horizon_manually_set` in this feature's migration and limit the feedback list to user-set horizons — is available if you want it; say so and I'll fold the flag in. **Confirm: no flag.**

4. **Grounded reason is persisted → one column.** Fix 2 surfaces the reason on hover/detail, so it must survive the job. Add one nullable text column `horizon_reason` on `goals`, written with the horizon (including the short-circuit's fixed reason). Payload-shape addition → `web/` regen (frontend follow-up, like 1.10.11's `source_refs` / 1.10.12's reason columns). **Confirm the column** (vs. reason-to-decision-log-only, which fails the fix's "UI surfaces it").

5. **Bounded like the briefing.** New `GoalHorizonSettings` caps mirror `BriefingSettings`; the horizon matrix is assembled in code (no tool-calling), each list capped with a cap-hit warning.

---

## Context the call will see (fix 1 — the horizon matrix)

Only gathered when the `target_date` short-circuit (call 2) didn't already decide it. All in code first, capped, cap-hit warnings:

- **Preferences** — `load_preferences(db, user_id)` (N-60).
- **Other goals + their horizons** — `load_open_goals` (already returns horizon); serves as both "the user's sense of short vs long" and the past-choices feedback (call 3).
- **Goal scope signal** — the goal's own title/description (concrete near deliverable vs ongoing aim) — already passed; the enriched prompt leans on it explicitly.
- `target_date` when present-but-not-decisive (if call 2 keeps a borderline band) is passed as context rather than short-circuiting.

Assembled in a new `core/goals/horizon_inputs.py` (mirrors 1.10.12's `tasks/priority_inputs.py`), reusing `load_preferences` + `load_open_goals`.

---

## Slices (read-along, verify each)

### Slice 1 — schema + migration + prompt version + short-circuit (cheap structural win first)
- `GoalHorizonGuess` gains `horizon_reason: str | None`.
- Migration: one nullable `horizon_reason` text column on `goals` (confirm head at build time; off the consolidation tip — see the two-heads note).
- `GOAL_HORIZON_GUESS_PROMPT_VERSION = "goal_horizon_guess@1"` (D-11), recorded on the decision-log row.
- `target_date` short-circuit in `guess_goal_horizon` (call 2): decisive date → code-derived horizon + fixed reason, no LLM call; `GoalHorizonSettings.GOAL_HORIZON_SHORT_TERM_MONTHS`.
- Fix the stale `low`-tier/N-11 docstring.
- Round-trip the migration on real Postgres; a unit test for the short-circuit boundaries; ruff/mypy/pytest green.

### Slice 2 — horizon-matrix gatherer
- `core/goals/horizon_inputs.py`: `gather_goal_horizon_inputs(db, user, goal)` → a frozen dataclass (preferences, other_goals_with_horizons), capped via `GoalHorizonSettings`, cap-hit warnings, ends with a commit (don't hold the read txn through the LLM call — same rule as the briefing).
- Reuse `load_preferences` + `load_open_goals` (exclude the goal itself from its own context).
- Unit test the gatherer against a seeded set (caps hit, self-exclusion, horizons surfaced).

### Slice 3 — rebuilt engine + wire the reason through
- `call_goal_horizon_guess_llm` takes the gathered inputs, renders the matrix into the user message, new versioned `SYSTEM_PROMPT` asking for horizon **with a one-line grounded reason**.
- `guess_goal_horizon` (jobs.py): short-circuit first (slice 1); otherwise gather inputs → call → write `horizon` + `horizon_reason` together, still guarded by the `horizon is None` WHERE clause (the reason rides the same conditional update, so it can't land on a horizon the user meanwhile set).
- One `ai_decision_log` row per completed guess (metadata only: horizon set, whether short-circuited, prompt version, tier — no goal content). Four-logging-services check: decision-log = this; redaction/PHI-access = N/A (single-user own-data field guess, reads only this user's own goals/prefs — no cross-record or external fetch); budget = 1.14 gateway records the call (the short-circuit spends nothing).
- Live Ollama smoke: a dateless ongoing-aim goal → long_term with a scope-citing reason; a goal with a near target_date → short-circuited, no call. ruff/mypy/pytest green.

### Frontend (follow-up, not this backend feature)
`web/` openapi.json + schema.d.ts regen for `horizon_reason`, and the hover/detail surface — tracked as a frontend item (same handling as 1.10.11's N-63 / 1.10.12's reason columns).

---

## Reused / not rebuilt (laziness ledger)
- Preferences reader, open-goals loader, budget gateway, decision-log writer, the `horizon is None` conditional-update guard, the ARQ retry/backoff in `guess_goal_horizon` — all exist; this wires them together, adds the matrix prompt, one column, and the date short-circuit.
- **No** new sticky flag / feedback table (call 3), **no** reflection pass (Tola), **no** tier change (call 1), **no** shared base with #9 (built standalone, extract later only on a third consumer), **no** calendar read (horizon doesn't need the day's schedule — that's #9's priority matrix, not this one).

## Risk
- Live DB migration + the Ollama smoke can't run until Docker is up (same N-58/N-61/N-63 class as the rest of the consolidation). Logic is unit-verifiable; the real round-trip is owed with the others.
- **Two-heads merge chore with 1.10.12** (both add a migration off the same tip) — expected, reconciled at merge, not a build blocker.
- If the branch's base tip moves (consolidation push), this rebases onto main cleanly — the only engine touching `goal_horizon_guess.py` / `goals/jobs.py`.
