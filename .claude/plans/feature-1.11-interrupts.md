# Feature 1.11 — Interrupts (LLM→user structured-ask tool)

**Definition (decisions-log 2026-12-01):** an interrupt is a **chat-agent tool the LLM calls mid-run to get input from the user**. The agent poses a structured question → the run **suspends** → the question is delivered to the channel and rendered by a dedicated component → the user **picks option(s) or types free text** → the answer returns as the tool result and the run continues. Two types: **single-answer** (radio, ≤3 options + free text, returns one) and **multi-select** (checkbox, n=9 options + free text, returns a list). Full-stack.

**Branch:** `feature/1.11-interrupts` off **`main` (`c59c273`)** — 1.11 needs only 1.10.5 (conversation/message model) and 1.10.7 (`agent_run` suspend/resume), both on main. Branching off main (not the unpushed engine-rebuild consolidation, which 1.11 does not depend on) lets it land independently of the push decision. **§1 call** if you'd rather stack it on the consolidation tip.

**Not a rebuild of anything** — net-new feature. Reuses heavily (see the laziness ledger).

---

## The big reuse (why this is smaller than it looks)

Already built, 1.11 leans on it:
- **`MessageType` already has `"interrupt"`** and `MessageBase.payload` is explicitly reserved "1.11/1.12 add their payload types" (`schemas/message.py`). `FeedOption` is already the **code-assigned** option shape (`id` given by code "1".."n", never the AI — exactly our convention).
- **In-app answer path exists** for single-answer: `FeedResponseCreate` (option_id XOR text), `core/feed/resolution.py`, `GET /feed/{id}/response`, `MessageUpdateInternal.resolved_option_id/_text`.
- **Agent suspend/resume exists**: `run_agent`→`AgentSuspended`→persisted `agent_run`→Telegram keyboard→`resume_agent_run`→`resume_agent` (`core/llm/agent.py`, `core/telegram/jobs.py`). The y/n/always **write-confirm is the sibling case**; interrupts reuse the same spine.

Genuinely new: the `ask_user` tool + the **"ask" suspension kind** (resume feeds an *answer*, not a run/skip), the **multi-select** answer shape (a list), Telegram multi-select interaction, and the **frontend interrupt component**.

---

## §1 — Calls to confirm before building

1. **Branch off `main`** (above), not the consolidation. Confirm.
2. **Frontend signal = typed `interrupt` message, not tags.** Your "special tags around the printed question" idea works, but the message is *already* a typed `interrupt` row with `options` + a payload — the frontend renders from that (SSE/feed), no regex-parsing prose. Recommend typed payload; it's less brittle and the type already exists. Confirm (or go with tags).
3. **Multi-select scope.** Build single-answer fully on **both** channels (Telegram + in-app). Build multi-select fully **in-app**, and on **Telegram as tap-to-toggle ✓ + a Done button** (not much more than single). Confirm, or defer Telegram multi-select.
4. **Return shape.** Single → one string (the chosen option's text, or the free text). Multi → a list of strings = the checked options **plus** the free-text entry if the user added one (so "add your own" composes with checks). Confirm the compose rule.
5. **Write-confirm: sit beside, don't refactor.** Keep the working y/n/always confirm as-is; add `ask_user` as a second suspension kind sharing the `agent_run` plumbing. Folding confirm *into* `ask_user` is a refactor with no new capability (YAGNI). Confirm.
6. **Frontend component in 1.11.** You want the plan to cover both sides, so the React component is a slice here (not punted to the F1.x track). The backend slices still stand alone (Telegram exercises them), so the frontend slice can land after. Confirm.

---

## Mechanism (how a turn flows)

1. The agent (mid-ReAct, in `generate_chat_reply` / `resume_agent_run`) calls **`ask_user(question, options, multiselect)`**. Code assigns option ids "1".."n" (FeedOption convention); caps at 3 (single) / 9 (multi); always renders a free-text affordance (not an LLM option).
2. The tool is flagged `interrupts=True`, so `run_agent` **suspends** before "running" it (there's nothing to run server-side — the answer comes from the user). It returns `AgentSuspended(kind="ask", question, options, multiselect, state)`.
3. The caller (same code that today persists the confirm suspension): persist an `agent_run` (status **`awaiting_answer`**) with the serialized `state`, **and post an `interrupt` message** (`type="interrupt"`, `options=[FeedOption…]`, `payload=InterruptPayload(multiselect=…)`, linked to the run) into the conversation. Telegram: send the question + an **ask keyboard** (single: one button per option; multi: toggle buttons + Done).
4. The user answers:
   - **Telegram tap** → callback `agi:<run_id>:<option_id>` (single) or `agi:<run_id>:tog:<option_id>` … `agi:<run_id>:done` (multi).
   - **Telegram free text while a run is `awaiting_answer`** on this conversation → that text is the answer (new routing in `process_telegram_message`: a pending ask short-circuits normal chat).
   - **In-app** → `POST /feed/{id}/response` extended with `option_ids: list` for multi; resolving an interrupt message enqueues the resume.
5. **Resume**: `resume_agent(state, answer=…)` feeds the answer as the `ask_user` tool's observation (`tool` message) and continues the loop — ends in a reply or suspends again. Mark the interrupt message resolved (`resolved_option_id`/`resolved_text` — extend for multi).

---

## Slices (read-along, verify each)

### Slice 1 — the `ask` suspension kind in the harness (no delivery yet)
- `core/llm/agent.py`: `Tool.interrupts: bool=False`; in `_drive`'s pending drain, an `interrupts` tool **suspends** (like a write, but always — no grant). `AgentSuspended` gains `kind: Literal["confirm","ask"]` and, for ask, `question`/`options`/`multiselect`. Generalize `resume_agent`: for `kind="ask"`, the pending call's observation = the user's answer (serialized), outcome `(name, True)`, no run/skip; `kind="confirm"` unchanged.
- Unit tests (`test_agent.py`): an ask tool suspends; resume with an option answer and with a free-text answer continues the loop and the model sees the answer as the tool result. (Mirrors the existing confirm tests.)

### Slice 2 — the `ask_user` tool + schemas
- `core/llm/agent_tools.py`: `ask_user` ToolDefinition (`question: str`, `options: list[str]` ≤3/≤9, `multiselect: bool`) + a handler that's never run server-side (the suspension carries it); code caps/validates options and assigns ids.
- `schemas/message.py`: `InterruptPayload(multiselect: bool)` added to the `payload` union; `MessageUpdateInternal.resolved_option_ids: list[str] | None` for multi. `agent_run` link: add `agent_run_id: uuid | None` on the message (migration) **or** store it on the payload — pick the column (queryable on resolve). `AgentRunStatus` gains `"awaiting_answer"`.
- Unit tests: option-cap enforcement, id assignment, payload round-trip.

### Slice 3 — persist + deliver on Telegram (single-answer end-to-end)
- Wire the ask suspension where the confirm one is handled (`core/llm/chat.py` persist path + `core/telegram/jobs.py`): on `AgentSuspended(kind="ask")`, create the `awaiting_answer` run + post the `interrupt` message + send an **ask keyboard** (new `ask_keyboard(run_id, options)`); callback prefix `agi:`; `_handle_agent_ask` enqueues `resume_agent_run` with the answer; a free-text reply while `awaiting_answer` routes as the answer.
- Resolve the interrupt message (`resolved_option_id`/`resolved_text`) on answer; double-answer is a no-op (claim the run, like confirm).
- Live Ollama smoke: the agent asks a single-answer question → tap an option → run resumes with it → reply reflects the choice; and the free-text path.

### Slice 4 — multi-select (Telegram toggle+Done + in-app shape)
- Telegram: toggle buttons (re-render with ✓) + Done; the accumulated selection + optional free text resumes the run as a list.
- `schemas/message.py` / `core/feed/resolution.py` / `GET /feed/{id}/response`: `FeedResponseCreate` extended — `option_ids: list[str]` (multi) alongside the existing option_id/text; resolving an interrupt message enqueues `resume_agent_run`. Keep the single path exactly as is.
- Tests: multi resume returns the list; selected + added free text composes (§1 call 4).

### Slice 5 — frontend interrupt component (`web/`)
- Regen `web/openapi.json` + `schema.d.ts` for the `interrupt` payload/options and the extended feed-response.
- A dedicated component rendered when a feed/SSE message is `type="interrupt"`: **radio variant** (single, ≤3 + free-text box) / **checkbox variant** (multi, ≤9 + "add your own" box); no pre-selection; posts to `POST /feed/{id}/response`. `pnpm typecheck`.
- **Shortcut:** SSE stream + the in-app POST-a-message feed were deferred to F1.2/F1.3; if the in-app feed isn't wired yet, this slice renders against the existing `GET /feed` read path and the resolve endpoint, and the live SSE push rides F1.3. (Comment it as `shortcut: renders via GET /feed poll until F1.3 SSE lands`.)

---

## Four-logging-services check (CLAUDE.md)
- **Decision log** — the agent run already writes one `ai_decision_log` row per completed run (1.10.7 slice 9); an interrupt is just a tool in that run (`ask_user` in the tool list). No new log.
- **Redaction / PHI-access** — N/A (single-user own-data; the question is the agent's, the answer is the user's own input).
- **Budget** — the `ask_user` tool makes no LLM call itself (it suspends); the surrounding agent calls are already metered by 1.14's gateway.

## Laziness ledger
- Reused: `MessageType "interrupt"`, `FeedOption`, `FeedResponse`/`resolution.py` (single), `agent_run` + `resume_agent_run` + the Telegram callback/keyboard pattern, the decision-log, the budget gateway.
- New and no more: the `ask` suspension kind, the `ask_user` tool, `InterruptPayload` + multi-select answer shape, the `agi:` Telegram handlers, the React component.
- **Not** built: a separate interrupt subsystem, a proactive "when to interrupt" engine (explicitly out of scope), unifying the write-confirm, a bespoke delivery/queue.

## Risk
- **Free-text-while-pending routing** on Telegram is the one behavioural subtlety — a typed message must resolve the pending ask instead of starting a new turn. One place (`process_telegram_message`), gated on an `awaiting_answer` run for the conversation; covered by a smoke.
- Stale un-answered runs sit `awaiting_answer` forever — **same as the existing `awaiting_confirmation`**, not solved here (no new problem).
- Live DB/Ollama smokes need Docker (owed, same class as the rest). Logic is unit-testable without it.
- Multi-select over Telegram inline keyboards (toggle re-render) is fiddlier than single — scoped to slice 4, and in-app is the first-class surface for it.
