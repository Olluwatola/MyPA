# Feature 1.10.7 — Chat-agent rebuild (engine #2, N-55)

**Branch:** `feature/1.10.7-chat-agent` (from `feature/1.10.5-conversation-model` tip `137c3ef`)
**Status:** PLAN — awaiting Tola's sign-off
**Source of truth:** `dumpbox/engine-review-fixes/engine-2-conversation.md` (+ `engine-6-notion-clarification.md`,
`engine-8-briefing-follow-up.md`). Builds on 1.10.5's conversation/message store.

Turns the single-shot `generate_conversation_reply` into a **tool-using, planning chat agent**. This is the
largest feature in Phase 1; it is built over many committed read-along slices, each leaving the app green.

---

## 1. Scope decisions (Tola, 2026-11-28, via interrupts)

**Full spec, no MVP cut** — everything in the engine-2 review is in scope:
1. **Full agent**, not an MVP — tools + ReAct + intake router + plan-and-execute + goal prioritization +
   world-modelling + summarize-the-middle context + verification + reflection + confirm/preview + permanent-grant.
2. **Tool-calling on BOTH adapters** (Anthropic + OpenAI-compatible) so the agent can be live-validated against
   local Ollama despite N-12.
3. **Write tools included now**, confirmed via **Telegram inline-keyboard** buttons; the in-app confirm/preview
   arrives with F1.2.
4. **The Notion clarification fold (#6) is in 1.10.7** — the dedicated clarification conversation + full Notion
   tool suite, built on top of the base agent.

"Full spec" sets the scope, not the commit size: the build is still sliced and each slice is reviewed and
committed on its own (the 1.10.5 workflow).

---

## 2. Hard prerequisite — tool-calling in the provider layer

The model layer has **no tool-calling** today: `LlmProvider.complete` takes `messages` + an optional
`response_format` (structured JSON) and returns `.text` only. Nothing ships until this is extended. Good news: the
Anthropic adapter already *uses* tool-use internally (a forced single tool-call for structured output), so the
shape is familiar.

**Protocol changes (`core/llm/provider.py`):**
- `LlmMessage`: add a `tool` role; add optional `tool_calls: list[ToolCall] | None` (assistant turns) and
  `tool_call_id: str | None` (tool-result turns). Keep `content` optional when `tool_calls` is set.
- New `ToolDefinition` (name, description, `parameters` = a Pydantic `model_json_schema()`) and `ToolCall`
  (id, name, arguments-as-dict).
- `LlmProviderCompletionRequest`: add `tools: list[ToolDefinition] | None` and `tool_choice`.
- `LlmCompletionResult`: add `tool_calls: list[ToolCall] | None` and `stop_reason` (`end_turn` | `tool_use`).
- `LlmService.complete`: thread `tools`/`tool_choice` through.

**Anthropic adapter:** pass `tools` as `input_schema` tools (not forcing `tool_choice`), parse the response's
`content` blocks into text + `tool_use` blocks → `tool_calls`, surface `stop_reason`. Tool results go back as a
`user` message carrying `tool_result` content blocks (by `tool_use_id`). Structured-output path is unchanged (it's
a special case: one forced tool).

**OpenAI-compatible adapter:** pass `tools` as `{type: "function", function: {...}}`, parse
`choices[0].message.tool_calls`, map `finish_reason == "tool_calls"`. Tool results go back as `role: "tool"`
messages with `tool_call_id`. Works for OpenAI, OpenRouter, and **Ollama** (qwen2.5 supports tools).

**Self-check:** unit tests for both adapters (tool defs serialized, a tool-call response parsed, a tool-result
round-trip) + a **live Ollama tool-call smoke** (N-12's local path).

---

## 3. Architecture

```
inbound turn ─► intake router (cheap classify)
                   │ simple            │ complex / tool-worthy / unsure
                   ▼                   ▼
             one-shot reply       agent run (ReAct loop)
             (today's path)        │  think → tool_call → run tool → observe → …
                                   │  read tools: run inline
                                   │  write tool + not granted: SUSPEND → confirm on Telegram → resume
                                   │  plan-and-execute for multi-step; world-model before a suggestion
                                   ▼
                              final reply (verified) ─► stored as the conversation's assistant message
```

- **`core/llm/agent.py`** — the harness: builds the prompt (context pipeline §4), calls the model with the tool
  catalogue, dispatches `tool_calls` to handlers, appends observations, loops to a max step budget, returns the
  final reply. Channel-agnostic (Telegram now, in-app via F1.2 later) — same reuse principle as
  `generate_conversation_reply`.
- **Tool registry** — each tool is `ToolDefinition` + an async handler `(db, user_id, args) -> observation`.
  Handlers wrap existing CRUD/core (tasks, goals, calendar, Notion, memory) — **no new business logic**, scoped by
  `user_id`. A `writes: bool` flag marks a tool as needing confirmation.
- **Context pipeline (§4)** feeds the loop its messages.
- **Reasoning layers (§5)** sit around the loop.

### 3.1 The confirm guardrail + async resume — the key design decision

Telegram runs the agent as an ARQ job; a job can't block for a human. So a write that needs confirmation
**suspends the run**:
- Read tools run inline in the loop.
- A **write** tool call: if the user has a **permanent grant** for that action type → run inline. Otherwise →
  **persist the run state** (the transcript + the pending tool call), send a Telegram **confirm keyboard**
  ("Create task 'X'? ✅ Yes · ❌ No · ♾ Always"), and **end the job**.
- The confirm tap is a callback → a **resume job**: load the run, execute (Yes/Always) or skip (No) the pending
  tool, append the observation, and **continue the loop** from where it left off. "Always" also writes a grant.

This needs a persisted **`agent_run`** record (§6). *(Flagged as the heaviest piece — see §9. Alternative
considered: collect all writes and confirm once at the end, but that breaks dependent write chains, e.g. create-
then-schedule; rejected for the full agent.)*

---

## 4. Context management (spec §1 — primitives 2/4/6)

A context-assembly step before each model call:
- **Token-budget history, not last-10.** Keep newest turns in full up to a token budget (tier-aware, a setting).
- **Summarize the middle.** Protect head (conversation start) + tail (recent); summarize the middle into a running
  summary stored on the conversation (never drop old context entirely).
- **Summarize any oversized single item** (a long message/memory): keep top + tail, summarize the middle. Extends
  N-52 from extraction to chat.
- **Two explicit tiers:** the memory store stays the "important facts" tier (retrieved, never summarized); only
  conversational turns get summarized.
- **Preload bounded stable context:** inject the user's **name** + **learned `preferences`** (capped). Extraction
  already stores `preferences` — this is their first consumer (surfaces N-60's shared preference memory).

---

## 5. Reasoning & planning (spec §3 — primitive 10)

- **Intake router** — a cheap per-turn classifier: simple → one-shot reply (today's behaviour, fast/cheap);
  complex/multi-step/tool-worthy/unsure → the agent loop. Also escalates on a tool error or dependent steps.
- **Plan-and-execute** — multi-step requests: plan steps up front (optionally `high` tier), execute (optionally
  cheaper), **replan** when a step's result invalidates the plan.
- **Goal prioritization** — explicit hierarchy: hard constraints (safety/permissions) > the task > quality >
  efficiency; ties into the open-goals weighting already in replies.
- **World-modelling ("simulate before suggest")** — before a suggestion, simulate its effect on calendar/goals and
  pick the lowest-risk option. Most advanced; built last.

---

## 6. Data-model additions

| table/field | why |
|---|---|
| `agent_run` (new) | suspend/resume state: `conversation_id`, `user_id`, `status` (running/awaiting_confirmation/done), the serialized transcript (messages + tool_calls so far), the pending tool call, `created_at`. CASCADE on user. |
| `tool_grant` (new) | permanent-grant: `user_id`, `tool_name` (action type), `created_at`; `UNIQUE(user_id, tool_name)`. |
| `conversation.summary` (add) | the running "summarize-the-middle" summary (nullable text). |
| `message` prompt-version | carry the agent prompt/procedure version on assistant rows (D-11) — a nullable `prompt_version` column, or on `payload`. |
| `ai_decision_log` (new, metadata-only) | spec §6 / engine #1 fix: per agent run, which tools were called + outcomes, prompt version, no user content. (Overlaps 1.14's token ledger — basic rows now, the ledger is 1.14.) |

Each new table is one hand-written migration, verified + round-tripped on real Postgres (the 1.10.5 norm).

---

## 7. Tool catalogue (spec §2 + the #6 Notion suite)

Read (run inline): **tasks** search/list · **goals** list · **calendar/free-time** read · **memory** search
(explicit retrieval beyond the automatic RAG). **Notion** read page · surrounding blocks · summarize page · page
deep link · block deep link.

Write (confirm-gated): **create task** · complete/update task · **create goal** · update goal status · **link task
→ goal** · **schedule task into a free slot / create / move / cancel event** (overlaps 1.12 — reconcile) · **write
a Notion page/block** (reuse the 1.7 write-back) · **link a Notion block → goal** (`notion_block_link`).

All handlers wrap existing code; none invents persistence. Writes always confirm (unless granted).

---

## 8. The folds

- **#8 briefing follow-up (spec `engine-8`)** — a tapped briefing direction is treated as a chat turn: record the
  pick from the button's option id (no LLM detection), hand the direction's content to the agent as the user's
  turn; the agent generates the follow-up in the Today conversation. Removes `core/llm/briefing_follow_up.py` and
  the standalone `send_briefing_follow_up` LLM path (the job stays, now calling the agent). The typed path already
  routes through the reply (1.10.5 slice 3).
- **#6 Notion clarification (spec `engine-6`)** — an `insufficient_context` block (from #4) opens a **new dedicated
  clarification conversation** (kind `clarification`, NOT today's) seeded with the block + candidate goals; the
  agent and user go back and forth using the Notion tool suite until resolved (link block→goal, or create an
  item). Removes `core/llm/notion_clarification_resolution.py` and the one-shot resolver in `telegram/jobs.py`.
  **Subsumes N-59** (the resolver was fed the block id, not its summary) — the agent reads the real block via
  tools, so the bug can't recur.

---

## 9. Build slices (each one commit, app green between)

Ordered so each slice lands something working; the agent is usable from slice 4 on.

1. **Tool-calling in the provider layer** (§2) — protocol + both adapters + service; adapter unit tests + a live
   Ollama tool-call smoke. No behaviour change yet.
2. **Agent harness + read tools** (§3, §7-read) — `core/llm/agent.py` ReAct loop, tool registry, the read tools.
   Not wired to Telegram yet; tested in isolation + a live read-only agent smoke on Ollama.
3. **Context pipeline** (§4) — token-budget history, summarize-the-middle (+ `conversation.summary` migration),
   oversized-item summary, preload name+preferences.
4. **Wire the agent into chat + the intake router** (§5-router) — `process_telegram_message` routes simple →
   one-shot (today's reply), complex → the agent; replaces `generate_conversation_reply` as the entry. **First
   end-to-end agent on Telegram** (read-only).
5. **Write tools + confirm guardrail + resume** (§3.1, §6, §7-write) — `agent_run` + `tool_grant` migrations, the
   suspend→Telegram-confirm→resume path, permanent-grant, the write tools.
6. **Verification + reflection** (spec §5) — verify a tool succeeded before the reply claims it; light per-step
   self-reflection in plan-and-execute.
7. **Plan-and-execute + goal prioritization** (§5).
8. **World-modelling** (§5) — simulate-before-suggest.
9. **Prompt/procedure versioning + decision logging** (§4-versioning, §6 `ai_decision_log`).
10. **Fold #8** (briefing follow-up through the agent).
11. **Fold #6** (Notion clarification conversation + Notion tool suite + N-59 gone) — includes the `clarification`
    conversation kind and the Notion read/deep-link/link tools.
12. **Cleanup** — delete `briefing_follow_up.py`, `notion_clarification_resolution.py`, the old resolver path; drop
    dead config/tests.

## 10. Reconciliation (what this reshapes)
- **1.10.5** — `generate_conversation_reply` becomes the router's "simple" branch; the agent is the "complex"
  branch. The conversation/message store, routing, and nav are reused unchanged.
- **1.6 Telegram** — `process_telegram_message` calls the router/agent; the confirm keyboard reuses
  `build_inline_keyboard` + the callback path.
- **1.11 interrupts** — the confirm/preview guardrail built here IS the interrupt mechanism's write-confirm side;
  1.11 reconciles onto it rather than duplicating. Flag for the 1.11 plan.
- **1.12 Scouring** — the calendar/scheduling write tools overlap Scouring's scheduling; share the handlers.
- **In-app (F1.2/F1.3)** — the agent is channel-agnostic; the in-app confirm/preview UI + SSE delivery land with
  F1.2/F1.3. Telegram-only confirm until then.

## 11. Flagged decisions / dependencies (for sign-off)
- **The suspend/resume `agent_run` model (§3.1)** is the architecturally heaviest choice. Default: persist run
  state + resume on confirm. Confirm this before slice 5.
- **Observability vs 1.14** — basic tool-call decision rows now; the full token ledger + spend cap is 1.14, not
  built here. The agent should still refuse-at-cap once 1.14 exists — leave the seam.
- **World-modelling (slice 8)** is the fuzziest/most expensive; acceptable to ship 1.10.7 without it and add it
  last, if you'd rather gate it.
- **Live model behaviour** validated on **local Ollama** (both adapters get tools); Anthropic tool-use stays
  mock-tested until a paid key (N-12).
- **Tier cost** — the agent (especially plan-and-execute + world-model) makes many more calls than a one-shot
  reply; the intake router keeps simple turns cheap, but watch spend (another reason 1.14 matters).

## 12. Verification (per slice + end)
Project norm: ruff / mypy (≤ the D-07 baseline) / pytest green; every migration applied + round-tripped on real
Postgres with a `psql \d` check; a **live Ollama smoke** per agent-capable slice (tool-calling, the ReAct loop,
a write with confirm/resume). Anthropic tool path mock-tested (N-12).
