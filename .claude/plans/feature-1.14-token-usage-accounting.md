# Feature 1.14 — Token Usage & Billing Accounting (the LLM cost ledger)

- **Branch:** `feature/1.14-token-accounting` from `main` (current migration tip `e2b7f1c4a9d8`)
- **Depends on:** nothing (buildable in parallel with 1.10.7 — one coordination seam, see §10)
- **Date:** 2026-11-28
- **Spec source:** phase-tracker 1.14 row + CLAUDE.md "four logging services" (#4 LLM budget)

---

## §1 — What this is (and is not)

**Is:** the durable, per-call, per-user **token + cost ledger**. Every real LLM API call writes one
immutable row recording who, which model/tier, how many prompt/completion tokens, and the money cost
at the time. Per-user running totals are queryable for metering/billing and surfaced on an endpoint.

**Is not:** a payment integration, an invoice generator, or the refuse-at-cap gate. Those are:
- the **refuse-at-cap budget** (Redis daily cap) → **Feature 1.11**. 1.14 only *exposes the query* it reads.
- **payments / Stripe** → **Feature 2.6** (Phase 2).
- **`ai_decision_log`** (which tools ran, outcomes — no tokens) → built in **1.10.7**. Different grain,
  different table; see §7.

1.14 is the *persistent ledger* the phase-tracker calls "the billing foundation." The Redis cap is the
fast gate in front of it; this is the reconcilable truth behind it (and can rebuild the Redis counter if
it is ever lost).

---

## §2 — Industry grounding (what the research says we should do)

Consistent practitioner guidance (vendor + engineering blogs — no formal standard exists):

1. **Capture at a gateway, once per model call.** Route all calls through one choke point that attaches
   `user / feature / model`; log **one event per provider call, not per user message** — a single user
   turn fans out into routing, tool, and summarize calls, each with its own cost.
2. **Store the raw facts immutably; snapshot the cost.** Keep `model`, `provider`, `prompt_tokens`,
   `completion_tokens` on the row. Price **input and output separately**. Don't hardcode rates in a way
   that loses history — keep a **versioned price source** and **freeze the computed cost onto the row**
   so a later price change never rewrites old money.
3. **Raw rows first, aggregate later.** A `SUM` over an indexed table is fine at small scale; move to
   rollup tables only when writes/scans hurt.
4. **Idempotency matters when you *ingest* third-party usage events** (webhooks, Stripe meters) — a
   stable event id so retries don't double-bill. **We generate our own events in-process, exactly once
   per real API call, so this does not apply to us** (§9 names this explicitly rather than skipping it).
5. **The ledger is the source of truth and must be transaction-independent** — it must not roll back
   because the *caller's* business transaction rolled back (the tokens were still spent), and must not be
   rolled back by it.

Sources: [flexprice](https://flexprice.io/blog/how-to-meter-llm-tokens-usage-for-billing),
[elsontan](https://elsontan.com/blog/metering-llm-tokens-for-billing/),
[buildmvpfast](https://www.buildmvpfast.com/blog/cost-tracking-multi-model-ai-token-usage-attribution-2026),
[solisix](https://solisix.com/blog/usage-based-billing-guide),
[commet](https://commet.co/guides/usage-based-billing-for-ai),
[Stripe — AI usage-based billing](https://stripe.com/resources/more/ai-companies-and-usage-based-billing),
[dev.to — billing each event exactly once](https://dev.to/aman_dahiya/how-we-bill-each-event-exactly-once-113o).

---

## §3 — The capture point (the gateway)

Every LLM call in the app already funnels through **one method**:
`LlmService.complete(tier, messages, …)` in [service.py](../../backend/src/app/core/llm/service.py),
and the result **already carries `model`, `provider`, and `usage` (`prompt_tokens`/`completion_tokens`)**.
That is our gateway — capture here and we catch all **13 current call sites** (extraction, conversation,
briefing, briefing_follow_up, agent, notion_classification ×2, notion_initial_extraction,
notion_clarification_resolution, onboarding_synthesis, task_field_guess, goal_horizon_guess) **and every
retry** (`validation_retry.py` re-calls `complete`, so a retried call is correctly billed as a second
event) with no per-site logic.

**The change:** `complete` gains two **required, keyword-only** params:

```python
async def complete(
    self,
    tier: LlmTier,
    messages: list[LlmMessage],
    *,
    user_id: UUID,
    call_type: LlmCallType,   # Literal — see below
    max_tokens: int | None = None,
    ...
) -> LlmCompletionResult:
    result = await self._providers[tier].complete(...)
    await record_usage(user_id=user_id, call_type=call_type, tier=tier, result=result)
    return result
```

- **Required, not optional-with-default** — the type checker then forces every call site (and every new
  1.10.7 call site) to supply attribution. Silent unattributed usage is the one failure a billing ledger
  must not allow. (Rejected alternative: a `contextvar` set at the job boundary — implicit, easy to
  forget, hides attribution. Explicit params match house "fail loud" style.)
- `call_type` is a `Literal` (`LlmCallType = Literal["extraction", "conversation", "briefing",
  "briefing_follow_up", "agent", "notion_classification", "notion_initial_extraction",
  "notion_clarification", "onboarding_synthesis", "task_field_guess", "goal_horizon_guess"]`) so typos
  can't fragment the data.

**`record_usage` ([core/llm/usage.py], new)** opens **its own short-lived session** (`local_session`, the
pattern ARQ jobs already use) and commits the row **immediately, outside the caller's transaction** (§2.5).
It is wrapped in `try/except` + `logger.exception` — a ledger write failure must **never** fail the user's
actual work (same principle as the extraction `try/except` in `telegram/jobs.py`). Shortcut, flagged in
code: a DB hiccup drops that one row with no retry/outbox — acceptable at MVP scale; upgrade to an outbox
if lost rows ever matter for real invoicing.

---

## §4 — Data model: `llm_usage`

New table, append-only (no `SoftDeleteMixin` — same reasoning as `conversation`/`message`).

```python
class LlmUsage(Base, UUIDMixin, TimestampMixin):   # created_at = the call time / cursor
    __tablename__ = "llm_usage"
    __table_args__ = (
        Index("ix_llm_usage_user_id_created_at", "user_id", "created_at"),  # per-user period SUMs
    )

    user_id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE")
    )
    call_type: Mapped[str] = mapped_column(String(40))   # the LlmCallType value
    tier: Mapped[str] = mapped_column(String(10))        # high | medium | low
    provider: Mapped[str] = mapped_column(String(20))    # anthropic | openai | ollama
    model: Mapped[str] = mapped_column(String(80))       # from result.model (the real model used)
    prompt_tokens: Mapped[int] = mapped_column()
    completion_tokens: Mapped[int] = mapped_column()
    total_tokens: Mapped[int] = mapped_column()          # stored, so SUMs need no arithmetic
    cost_usd: Mapped[Decimal] = mapped_column(Numeric(12, 6))   # money = Numeric, never float
    price_version: Mapped[str] = mapped_column(String(20))      # which price snapshot set cost_usd
```

- **`Numeric(12, 6)`** for money (asyncpg returns `Decimal`) — never `float`.
- No datetime column beyond `TimestampMixin`'s (`DateTime(timezone=True)` already — avoids D-05).
- **`ON DELETE CASCADE`** matches the house pattern; note for Phase-2 payments: real billing retains
  usage after user deletion — revisit then (logged, not solved here).
- Nullable drill-down FKs (`conversation_id`, `agent_run_id`) deliberately **omitted** — YAGNI; `user_id`
  + `call_type` + time answers every current question. Add later if a cost-by-conversation view is wanted.

Schemas ([schemas/llm_usage.py]): `LlmUsageBase`, `LlmUsageCreateInternal` (written by `record_usage`),
`LlmUsageRead`, plus aggregate read schemas `UsageSummaryRead` (period, `total_tokens`, `total_cost_usd`,
and a per-`tier`/`model` breakdown). FastCRUD instance `crud_llm_usage` ([crud/crud_llm_usage.py]).

---

## §5 — Pricing & cost snapshotting

**`core/llm/pricing.py` (new):**

```python
PRICE_VERSION = "2026-11-28"          # bump whenever a rate below changes

class ModelPrice(NamedTuple):
    prompt_per_mtok: Decimal          # USD per 1M input tokens
    completion_per_mtok: Decimal      # USD per 1M output tokens

MODEL_PRICES: dict[str, ModelPrice] = {
    # rates filled from each provider's live pricing page at build time — do NOT guess
    "claude-opus-5": ModelPrice(...),  "gpt-5": ModelPrice(...),
    "claude-sonnet-5": ModelPrice(...), "gpt-5-mini": ModelPrice(...),
    "claude-haiku-4-5": ModelPrice(...), "gpt-5-nano": ModelPrice(...),
    # Ollama / local models self-hosted → 0 (tokens still recorded, cost 0)
}

def cost_for(model: str, usage: LlmUsage) -> Decimal:
    price = MODEL_PRICES.get(model)
    if price is None:
        logger.warning("No price for model %s — recording cost 0; add it to MODEL_PRICES.", model)
        return Decimal(0)
    return (price.prompt_per_mtok * usage.prompt_tokens
            + price.completion_per_mtok * usage.completion_tokens) / Decimal(1_000_000)
```

- **Input and output priced separately** (§2.2).
- **Cost is frozen onto the row** with `price_version`, so a future rate change never rewrites history
  (§2.2) — this is how we get the "versioned price table" benefit **without** a DB price table.
- **Unknown model → cost 0 + a loud warning**, never a crash: a new model name must not break the user's
  call or the ledger. Shortcut, flagged in code: prices live in code + redeploy; promote to a DB table
  only if prices need editing without a deploy.
- **Self-check (slice 1):** unit tests for `cost_for` — a known model (exact expected Decimal), an unknown
  model (0 + warning), and a zero-token call.

---

## §6 — Surfacing

`GET /api/v1/usage` ([api/v1/usage.py], new), `response_model=UsageSummaryRead`, `status_code=200`:
- **Self** (`get_current_user`): the caller's totals — today, this month, and a per-tier/model breakdown —
  via an indexed `SUM`/`GROUP BY` over `llm_usage` filtered by `user_id` + a `created_at` range.
- **Any user** (`get_current_superuser`, `?user_id=`): same, for billing/support.

Plus a small reusable helper `usage_today(db, user_id) -> UsageToday(tokens, cost_usd)` that **1.11's
daily-cap gate consults** — the one deliberate forward hook. 1.14 does **not** build the gate.

(No frontend in 1.14 — a usage screen is a later F-feature; the endpoint is the contract.)

---

## §7 — The four logging services (CLAUDE.md mandate)

This is an LLM-layer feature, so each is addressed, not silently skipped:

1. **Decision log / action audit** — **adjacent, not this feature.** `ai_decision_log` (which tools ran,
   outcomes, prompt version, *no tokens*) is built in **1.10.7**, per agent *run*. 1.14's `llm_usage` is
   per *provider call* (tokens + cost, no tools). Different grain → separate tables; both happen to fire
   from the same `complete` gateway. **Seam:** keep them separate; do not fold one into the other.
2. **Redaction audit** — **N/A.** `llm_usage` stores only counts, model, cost, `user_id`, `call_type`.
   No prompt/response content, no PII → nothing to redact.
3. **PHI/PII access audit** — **N/A.** 1.14 reads no personal records; it records numeric usage of a call
   the caller already made.
4. **LLM budget** — **this feature is the durable half of it.** The Redis daily *cap* (refuse-at-cap) is
   1.11; 1.14 is the Postgres ledger it reconciles against and the `usage_today` query it reads (§6).

---

## §8 — Out of scope (→ scope-guard.md)

Payment/Stripe (→2.6) · the refuse-at-cap gate (→1.11) · rollup/aggregate tables (YAGNI — raw `SUM`) ·
idempotency-dedup keys (N/A — in-process one-shot recording, §2.4) · outbox/retry for a dropped row
(YAGNI — try/except + log) · billing-period close & late-event handling (no external ingestion) ·
a DB-editable price table (code + `PRICE_VERSION`) · a frontend usage screen (later F-feature).

---

## §9 — Slices (read-along, each: ruff + mypy@14 baseline + full pytest + live DB smoke)

1. **Ledger foundation (no wiring).** `llm_usage` model/schema/CRUD + hand-written migration (down_rev
   `e2b7f1c4a9d8`, round-tripped on real Postgres) + `pricing.py` (table + `cost_for` + unit tests) +
   `usage.py` `record_usage` helper. Nothing calls it yet. *Verify:* migration round-trip, pricing tests,
   a manual `record_usage` insert appears correctly in psql.
2. **Wire the gateway.** Add required `user_id` + `call_type` to `LlmService.complete`; update all 13 call
   sites to pass them; `complete` calls `record_usage`. Update existing LLM tests for the new signature.
   *Verify:* a **live Ollama call** writes a row with real token counts (cost 0 for local); a mocked
   Anthropic result writes a row with a computed `cost_usd` + `price_version`; a `validation_retry` path
   writes two rows.
3. **Surfacing.** `GET /api/v1/usage` (self + superuser) + the `usage_today` helper. Regenerate
   `web/openapi.json` + `schema.d.ts` (additions only). *Verify:* live HTTP walkthrough — make a couple of
   calls, read today/month totals + breakdown, another user is 403 without superuser, superuser can query.

---

## §10 — Risks & the one coordination seam with 1.10.7

- **The `complete()` signature is the single collision point.** 1.10.7 is mid-flight on
  `feature/1.10.7-chat-agent` and **adds new call sites** (`agent.py`, the reworked `conversation.py`).
  Making `user_id`/`call_type` **required** means whichever branch merges second updates the other's call
  sites — a small, mechanical, type-checker-guided reconciliation, **not a logic conflict**. Recommended
  order: **land 1.14 first**, so 1.10.7 rebases onto the new signature and its agent-loop calls supply
  attribution from the start (an agent fan-out is exactly the multi-call-per-turn case metering needs).
- **Two migration heads** (1.14's `llm_usage`, 1.10.7's `agent_run`/`tool_grant`) both branch from
  `e2b7f1c4a9d8` → a trivial `down_revision` rebase at the second merge. Standard.
- **Prices are placeholders** until filled from live pricing pages at build (Opus/GPT-5-era rates); the
  structure is right, the numbers get confirmed in slice 1. Unknown-model → 0 keeps us safe until then.
- **A dropped row on DB failure** is silent-but-logged (§3). Fine for MVP; named, not hidden.

---

## §11 — Crash course: how a token/cost ledger actually works

Five ideas, in build order — this is the whole mental model:

1. **One gateway, one row per call.** Don't sprinkle "count tokens" at call sites. Find the single
   function every model call passes through (`LlmService.complete`), and record there. One user turn can
   become many model calls (router → tools → summary); each is its own cost, so each is its own row. Our
   gateway already receives the provider's `usage` in the result — we just persist it.

2. **Record raw facts, compute cost once, freeze it.** The row stores the *immutable truth*: model,
   provider, input tokens, output tokens. Cost is *derived* — input and output have different rates — so
   compute it at write time and **store the number plus the price version**. Why freeze it? Prices change.
   If cost were recomputed live, last month's bill would silently change under you. A stored `cost_usd` +
   `price_version` means history is permanent and auditable; bump `PRICE_VERSION` when a rate changes and
   only *new* rows use the new rate.

3. **The ledger is independent of the work.** Write the usage row in its **own transaction**, not the
   caller's. If extraction fails and rolls back *after* the LLM call, the tokens were still spent — the
   bill must stand. Equally, a failed usage write must not sink the user's reply. So: separate session,
   immediate commit, `try/except` around it. The ledger is the source of truth; everything else is
   downstream of it.

4. **You don't need idempotency here — know *why*.** The scary "exactly-once" machinery in billing blogs
   is for systems that **ingest third-party usage events** over a network, where retries re-deliver the
   same event and you must dedupe on a stable id. We **emit our own events in-process**, exactly once, the
   instant a real API call returns. A job retry genuinely calls the model again → genuinely new tokens →
   genuinely a new row. No duplicate event ever arrives, so no dedup key is needed. (Recognizing when a
   famous pattern *doesn't* apply is as important as applying it.)

5. **Raw rows now, aggregate later.** "Totals" is a `SUM … WHERE user_id = ? AND created_at >= ?` over an
   indexed column — trivial and exact. Only when row volume or scan cost actually hurts do you add hourly
   rollup tables. Build the simplest thing that's *correct*; scale the read path when a real number tells
   you to, not before.

The daily-cap gate (1.11) is just a fast Redis counter *in front* of this ledger; payments (2.6) read
*from* it. Build the truthful ledger first, cheaply, and both of those become easy later.
