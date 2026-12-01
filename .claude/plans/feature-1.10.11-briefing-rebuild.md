# Feature 1.10.11 — Briefing Rebuild (engine #7)

- **Branch:** `feature/1.10.11-briefing-rebuild` from **`feature/1.10.10-notion-classification`** (the
  completed one). It doesn't *need* 1.10.10's code, but basing on it means it **inherits the
  `ai_decision_log.conversation_id`-nullable migration** rather than duplicating it — though note the briefing
  actually has a `conversation_id` (see §5), so it wouldn't need nullable anyway. Rebase onto `main` as the
  chain merges (migration linearization handled at merge).
- **Date:** 2026-12-01
- **Spec:** `dumpbox/engine-review-fixes/engine-7-briefing.md` — the **N-52 gold standard** for bounded
  context; informational, writes nothing. Four flagged upgrades + versioning.

---

## §1 — What this is

The morning briefing is one `high`-tier single-shot call over inputs gathered + **fully bounded** in
[inputs.py](../../backend/src/app/core/briefing/inputs.py) ([briefing.py](../../backend/src/app/core/llm/briefing.py)).
It's the healthiest-bounded engine; the four upgrades make it *learn* and *ground* itself. It already threads
`user_id`/`call_type="briefing"` (1.14 budget done). It renders into the user's **Today conversation** (it
*opens* that day's conversation).

## §2 — Semantic memory + corrections feedback loop (fix 1 / N-60)

**(a) Inject user-preference semantic memory.** MyPA already extracts `preferences` (engine #1) but nothing
reads them. **Reuse `load_preferences(db, user_id)`** ([context.py](../../backend/src/app/core/llm/context.py) —
1.10.7 built it as N-60's shared reader, capped + de-duped) and inject the capped list into the briefing
prompt. *This is the same shared store engine #2 reads — one semantic-memory source, both engines use it; it's
also what 1.10.12/1.10.13 will consume, so wiring the reader here doesn't block them.*

**(b) Briefing-corrections feedback loop.** New `briefing_correction` table (`user_id`, `text`,
`invalidated_at` nullable, `created_at`) + CRUD + migration. For each new briefing, retrieve the **newest N
non-invalidated** corrections and inject them (`BRIEFING_CORRECTIONS_LIMIT`, bounded per primitive 6). Over
time the briefing follows "deadlines first" / "too long" / "stop surfacing X".
- **Capture (the one coupling point with 1.10.7):** a reply to a briefing that is a *correction* must get
  recorded. **[proposed]** minimal mechanism — a `record_briefing_correction(db, user_id, text)` helper + a
  cheap classify on the agent's briefing-reply path (fold #8 routes a briefing reply through the agent), or a
  small agent tool. Scoped in slice 3; flagged because it reaches into the chat agent.
- **Invalidation [proposed]:** newest-N + an explicit supersede (a later "actually, keep X" sets
  `invalidated_at` on the contradicted one). Start with newest-N + manual/age invalidation; richer semantic
  contradiction is a later refinement.

## §3 — Clickable source reference per suggestion (fix 3 / grounding)

Every `what_changed` bullet and every direction **attaches a reference to the real task/goal/meeting it's
based on** — the model can't claim something without a source, and the user gets a click-through.
- **Expose input ids** in `format_briefing_prompt` (the inputs already carry them; today the prompt hides ids
  — flip that to *cite* them as structured refs, still not in prose).
- **Schema:** `what_changed` items and `BriefingDirectionDraft` gain `source_refs: list[SourceRef]`
  (`SourceRef = {kind: task|goal|event, id}`). Stored on the briefing message's payload.
- **Grounding check (code, the anti-hallucination half):** validate every returned `source_ref.id` is one of
  the ids actually passed into this call; **drop/flag any the model invented** (it can't reference an item the
  user doesn't own). This is deterministic — no tool needed (the inputs are pre-gathered).
- UI renders each ref as a deep link (backend supplies the refs; the link rendering is frontend F-work).

## §4 — ReAct + reflection (fix 2)

- **Reflection pass [in]:** after the draft, one self-critique/revise call — is each bullet/direction grounded
  in a provided input, does it follow the injected corrections, is the length/deadline-weighting right? Revise
  or keep. Reuse the verify-then-revise pattern from 1.10.7's agent (`_verify_reply`). Records `verified=True`
  on the decision-log row.
- **Full ReAct tool-use [proposed — deferred]:** the inputs are already gathered + bounded and §3's refs are
  done in code, so a tool-calling loop adds little here. Kept out unless a concrete need appears (e.g.
  fetching a detail not in the bounded inputs).

## §5 — Prompt versioning (fix 4) + the four logging services

- `BRIEFING_PROMPT_VERSION` constant; on the decision-log row.
- **Decision log (`ai_decision_log`)** — built (1.10.7). **The briefing has a `conversation_id`** (today's
  briefing conversation it opens), so its row carries it — **no nullable seam needed** (unlike 1.10.9/1.10.10).
  `steps` = 1 draft + 1 reflection = 2, `verified` = reflected, `prompt_version`, `tools` metadata.
- **Redaction** — N/A.
- **Access audit (`ai_access_audit`)** — built (1.10.8). One row per briefing: `actor="briefing"`,
  `source_type="briefing_inputs"` (it reads tasks/goals/calendar/Notion + preferences + corrections — the
  whole bounded input set, no single source id → `source_id=None`), `purpose="briefing_composition"`.
- **Budget** — already via 1.14 (`call_type="briefing"`).

## §6 — Slices (read-along; each: ruff + mypy baseline + full pytest + a live check where possible)

1. **Learn: preferences + corrections.** Inject `load_preferences`; `briefing_correction` table/CRUD/migration;
   retrieve-newest-N-non-invalidated + inject; `BRIEFING_PROMPT_VERSION`; new config
   (`BRIEFING_PREFERENCES_LIMIT`, `BRIEFING_CORRECTIONS_LIMIT`). *(Capture lands in slice 3.)* Tests: capped
   preferences injected; newest-N non-invalidated corrections injected; an invalidated one excluded.
2. **Ground: source references.** Expose input ids; `source_refs` on `what_changed` + directions; the code
   grounding check (invented ids dropped); store refs on the briefing message payload. Tests: a ref to a
   non-input id is rejected; valid refs pass through to the message.
3. **Reflect + audit + capture.** The reflection/revise call; `ai_decision_log` (with the briefing
   `conversation_id`) + `ai_access_audit` rows; the `record_briefing_correction` capture hook on the agent's
   briefing-reply path. Tests: a weak/ungrounded draft is revised; a run leaves one decision-log + one
   access-audit row; a correction reply is recorded and shows up in the next briefing's injected set. Live: a
   real Ollama briefing over a fixture input set, with a seeded correction visibly changing the output.

## §7 — Risks / notes

- **Correction capture couples to 1.10.7** (§2b) — the only reach outside the briefing path. Kept minimal (a
  helper + a cheap classify on the existing briefing-reply route) and isolated in slice 3; the store/retrieve/
  inject half (slice 1) stands alone and is useful even before capture is wired.
- **Source-ref schema change** (§3) alters `BriefingDraft` (`what_changed` goes from `list[str]` to
  objects-with-refs) → the briefing message payload shape changes; the `TodayBriefingRead`/feed consumers and
  `web/` schema regen must follow (checked in slice 2).
- **Reflection doubles the briefing's LLM calls** (draft + reflect) — one-per-user-per-day `high`-tier, so the
  cost is accepted (same reasoning as the briefing being `high` at all); the budget cap (1.10.10.a) still
  applies.
- **N-60 shared reader** — `load_preferences` is the shared semantic-memory reader; 1.10.11 wires it for the
  briefing, 1.10.12/1.10.13 reuse it. The `briefing_correction` store is briefing-specific (not shared).
- Live Google Calendar / Notion inputs stay mock-tested (N-14/N-16/N-24); the live check drives the composer
  against Ollama with fixture inputs.
