# Feature 1.10.9 — Onboarding Synthesis Rebuild (engine #3)

- **Branch:** `feature/1.10.9-onboarding-synthesis` from **`feature/1.10.8-memory-extraction-debounce`**
  (needs `ai_access_audit` + `record_usage`; rebase onto `main` when 1.10.8 merges). Chain
  1.10.8 → 1.10.9 → 1.10.10.a. (1.10.10 Notion runs in parallel off 1.10.8.)
- **Date:** 2026-12-01
- **Spec:** `dumpbox/engine-review-fixes/engine-3-onboarding-synthesis.md` — **the healthiest engine reviewed**;
  propose-only (nothing auto-created; the user ticks each checklist candidate), so verification is built in.
  Two real fixes + versioning.

---

## §1 — What this is

Synthesis is the one pass that looks **across** a run's per-item summaries for cross-item themes and proposes
candidate goals for the onboarding checklist. Today ([onboarding_synthesis.py](../../backend/src/app/core/llm/onboarding_synthesis.py))
it **flat-concatenates every summary** into one `medium`-tier call and returns `GoalSynthesisResult`. Two fixes
+ versioning. It already threads `user_id`/`call_type="onboarding_synthesis"`, so **1.14 budget capture is done**;
`clamp_item`, `embed_texts`/`cosine_similarity`, `load_open_goals`/`format_goals_for_prompt`, and the
`ai_decision_log`/`ai_access_audit` writers (1.10.8) all exist to reuse.

## §2 — Cluster-then-synthesize (fix 1 / N-19)

- **Flat concat → semantic clusters.** Email summaries are already embedded (`embed=True`); **flip the
  onboarding calendar path to `embed=True`** too ([integrations/jobs.py:376](../../backend/src/app/core/integrations/jobs.py#L376); they're already recurring-dedup'd).
  Cluster the run's email + calendar summaries by cosine (greedy, reuse `cosine_similarity`) into topic groups.
- **Synthesize per cluster**, for clusters with **≥2 related items** (cross-item patterns are the point) — one
  `medium` call per qualifying cluster over that cluster's summaries. This **bounds each call's input (closes
  N-19's overflow)** and asks the model to find a theme *inside* a related group, not across a random pile
  (cuts noise). **Scope unchanged** — still the recent starred/important emails, **not all mail** (Tola).
- **Secondary safety net:** an individual over-large summary is clamped (reuse `clamp_item`) before it joins a
  cluster's input.
- **[proposed]** singleton clusters (1 item) are **dropped** (a lone item rarely implies a trackable goal, per
  "preferring ≥2"); a new `ONBOARDING_CLUSTER_SIMILARITY_THRESHOLD` (default = the goal-dedup threshold).
  *Per-cluster calls raise the call count vs today's single call — acceptable: onboarding is a one-time,
  `medium`-tier event.*

## §3 — Inject existing goals + "extend goal" (fix 2 / N-56)

- **Inject the user's last ~20 open goals (with ids)** into each synthesis prompt (reuse `load_open_goals`
  capped to 20 + `format_goals_for_prompt`, which already numbers them) so the model avoids re-proposing
  what the user has. Downstream dedup (`items/dedup.py`) stays as a backstop.
- **Extend, don't just drop.** When a candidate near-duplicates or adds new context to an injected goal, the
  model emits an **extend-suggestion** instead of a new-goal one. Schema: add **`extends_goal_id: UUID | None
  = None`** to `SuggestedGoal` ([schemas/goal.py:110](../../backend/src/app/schemas/goal.py#L110) — the one
  canonical shape for LLM output + the `onboarding_suggested_goals` JSONB + the client POST; one optional
  field flows through all three). Both new and extend candidates land on the checklist; the harness applies
  the chosen ones.
- **Apply path** ([goals/onboarding.py](../../backend/src/app/core/goals/onboarding.py)): `drop_existing_goal_suggestions`
  (post-synthesis, in the job) becomes **classify**, not drop — a near-dup of an existing goal is kept as an
  extend-suggestion (`extends_goal_id` set) rather than removed. `resolve_checked_suggestions` (in
  `POST /onboarding/goals`) and the route apply a checked extend by **updating** that goal — **enrich only,
  never overwrite**: fill blanks / respect `manual_edit_flags` (reuse `fill_blanks` + `manual_edit_flags`,
  the same sticky machinery dedup already uses). Chosen over a live `update_goal` tool (Tola) — keeps #3
  **propose-only** and its built-in verification; no fetch-all, no ReAct.

## §4 — Prompt versioning (fix 3 / D-11)

`ONBOARDING_SYNTHESIS_PROMPT_VERSION` constant beside the (updated) `SYSTEM_PROMPT`; stored on the
`ai_decision_log` row per run (§5). Same single-constant shape as the other engines.

## §5 — The four logging services (CLAUDE.md)

1. **Decision log (`ai_decision_log`)** — built (1.10.7). **Needs `conversation_id` NULLABLE** (onboarding
   has no conversation) — **the same shared seam 1.10.10 needs**: whichever of 1.10.9/1.10.10 lands first
   owns the one-line migration + model/schema change; the other **checks and skips it**. Write one row per
   run: `prompt_version`, `steps`=number of cluster calls, `verified`=False, `tools=[{"engine":
   "onboarding_synthesis","clusters":N,"new":X,"extend":Y}]` (metadata only).
2. **Redaction** — **N/A** (no de-identification).
3. **Access audit (`ai_access_audit`)** — built (1.10.8), no schema change. Write per run:
   `actor="onboarding_synthesis"`, `source_type` rows for the email + calendar read (`source_id=None` — a
   run has no single source id; the read is the whole onboarding batch), `purpose="onboarding_synthesis"`.
4. **Budget** — already handled: synthesis calls `complete` → `record_usage` (1.14),
   `call_type="onboarding_synthesis"`.

Both rows are written from `run_onboarding_ingestion` (the orchestrator), after synthesis.

## §6 — Slices (read-along; each: ruff + mypy baseline + full pytest + a live check where possible)

1. **Cluster-then-synthesize (N-19).** Flip calendar `embed=True`; cluster the run's summaries; per-cluster
   `medium` synthesis over ≥2-item groups (singletons dropped); `clamp_item` safety net;
   `ONBOARDING_SYNTHESIS_PROMPT_VERSION` + `ONBOARDING_CLUSTER_SIMILARITY_THRESHOLD`. Tests: related items
   cluster together; a cluster yields a themed goal; a singleton is dropped; an oversized summary is clamped.
   Live: a real Ollama synthesis over a small clustered fixture.
2. **Inject goals + extend (N-56).** `SuggestedGoal.extends_goal_id`; inject last-20 goals-with-ids into the
   prompt; `drop_existing_goal_suggestions` → classify (new vs extend); `resolve_checked_suggestions` + the
   `POST /onboarding/goals` route apply a checked extend as an enrich (blanks only, `manual_edit_flags`
   respected). Tests: a candidate matching an existing goal becomes an extend-suggestion; applying it enriches
   only blank/non-sticky fields; a genuinely new candidate still creates; the client can't overwrite a sticky
   field via an extend.
3. **Audit wiring.** `ai_decision_log.conversation_id` nullable (migration — **or reuse 1.10.10's if it
   landed first**); write the decision-log + access-audit rows from `run_onboarding_ingestion`. Tests: a run
   leaves one decision-log row (right prompt_version, cluster/new/extend counts) + the access-audit rows, no
   content.

## §7 — Risks / notes

- **Per-cluster call count** (§2) — onboarding is one-time + `medium` tier, so N small calls is accepted; the
  pre-cluster bound is what closes N-19. A huge run with many clusters is still bounded per call.
- **Shared `ai_decision_log` seam with 1.10.10** (§5) — coordinate so only one of them writes the nullable
  migration; the second checks the column and skips. Branch both off 1.10.8 until it merges.
- **`extends_goal_id` is a client-posted field** (it round-trips through the JSONB + POST) — the apply path
  must **re-validate** that the id is one of the user's own open goals before updating (never trust the
  posted id), and the enrich respects `manual_edit_flags`. Trust-boundary check, in slice 2.
- **N-29 unchanged** — a goal created from this same onboarding run still can't be a link target (it doesn't
  exist yet); out of scope here.
- Live onboarding path stays mock-tested beyond the Ollama synthesis check (no real Gmail/Calendar creds —
  N-14/N-20).
