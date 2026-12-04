# The four AI logging services, in full

*Technical deep-dive · MyPA design blog*

Companion to the [narrative](narrative.md). Here are the actual tables, the write paths, the cap
gate, and the trade-offs we took.

## The checklist

Every feature that calls a model goes through four logging services. We name each one's status
explicitly in the plan — applied, or N/A with a reason — so a silently-skipped log is never confused
with a decision to skip it.

1. **Decision log / action audit** — what the AI decided and did.
2. **Redaction audit** — each de-identification pass and reinsertion.
3. **PHI/PII access audit** — the AI reading personal records.
4. **LLM budget** — spend against a per-user daily cap.

MyPA builds 1, 3, and 4; 2 is N/A (no de-identification step for a single-user own-data agent). Below
is each as it actually exists in the codebase.

## 1. Decision log — `ai_decision_log`

One row per engine run that produced an outcome. Metadata only.

```python
class AiDecisionLog(Base, UUIDMixin, TimestampMixin):
    __tablename__ = "ai_decision_log"
    user_id:         Mapped[UUID]                    # FK users.id, indexed
    conversation_id: Mapped[UUID | None]             # nullable — see below
    prompt_version:  Mapped[str]   = mapped_column(String(40))
    steps:           Mapped[int]
    verified:        Mapped[bool]                     # did the reply go through the verify pass
    tools:           Mapped[list]  = mapped_column(JSONB, default_factory=list)
    # tools: [{"tool": "search_tasks", "ok": true}, ...] — names + outcomes in call order, NO args
```

Three things are load-bearing:

- **`prompt_version`.** Every engine's system prompt carries a version constant
  (`EXTRACTION_PROMPT_VERSION`, `NOTION_CLASSIFICATION_PROMPT_VERSION`, …) bumped whenever the prompt
  text changes. Stamping it on the row is what makes a regression *attributable*: after a prompt
  edit, you can tell which outputs came from which prompt, roll back, and compare revisions. Without
  it, "the assistant got worse last Tuesday" is unfalsifiable.
- **`tools` is names and outcomes only — never arguments.** `{"tool": "create_task", "ok": true}`
  tells you the agent created a task and it worked. It does *not* tell you the task's title, because
  that's user content and content never enters an audit row. This is the redaction/PHI boundary
  enforced at the schema, not by convention.
- **`conversation_id` is nullable.** It started `NOT NULL` — every decision came from a chat turn.
  Then the engine rebuild wired the decision log into engines with *no* conversation (Notion
  classification, the field-guess engines), so we dropped the constraint
  (`ALTER COLUMN … DROP NOT NULL`). One migration, shared across every engine rebuild that writes a
  conversation-less row — deliberately owned by whichever rebuild landed first so two of them didn't
  race a migration on the same table.

The row is written from the engine handler *after* it persists its work, carrying the mode, outcome,
and counts in `tools`/`steps`.

## 2. Redaction audit — N/A, on the record

MyPA has no de-identification step: it's a single-tenant assistant operating over one user's own
data, so there's nothing to strip and reinsert, and therefore nothing to audit. We record that
verdict in the decision log and in each engine's review rather than omitting it — "the 4th of the
four logging services; named, not silently skipped." (In a multi-tenant or PHI system this log is
mandatory; the checklist is the same, the answer is different.)

## 3. Access audit — `ai_access_audit`

One row each time an engine reads a user's records to work over them. Also metadata only.

```python
class AiAccessAudit(Base, UUIDMixin, TimestampMixin):
    __tablename__ = "ai_access_audit"
    user_id:     Mapped[UUID]                 # FK users.id, indexed
    actor:       Mapped[str] = String(40)     # the engine that read, e.g. "extraction"
    source_type: Mapped[str] = String(20)     # conversation | email | calendar | notion
    purpose:     Mapped[str] = String(60)     # why, e.g. "memory_extraction"
    source_id:   Mapped[UUID | None]          # id of the thing read; nullable
```

The split from the decision log is intentional: **"what it read" and "what it did" are different
questions.** The access audit answers the first (actor/user/source/purpose, no content); the
decision log answers the second (tools/outcomes/prompt). You frequently want one without the other —
e.g. "show me every time an AI engine touched this user's Notion" is purely an access query.

Write granularity is chosen per engine: Notion classification writes **one access row per page
read**, not per block, because the unit of access is the page fetch. A small
`record_notion_page_access(db, user_id, page_id)` helper sits at each `fetch_all_blocks_recursive`
call site.

Both audit tables are **plain append-only rows, no hash-chain.** We considered a tamper-evident hash
chain (each row hashing the previous, as in a stricter compliance system) and declined it as
over-engineering for a single-user MVP — a locked default we can revisit, not a door we closed.

## 4. Budget — `llm_usage` + the cap gate

The ledger is one immutable row per *real* provider call:

```python
class LlmUsage(Base, UUIDMixin, TimestampMixin):
    __tablename__ = "llm_usage"
    __table_args__ = (Index("ix_llm_usage_user_id_created_at", "user_id", "created_at"),)
    user_id:           Mapped[UUID]                      # FK users.id
    call_type:         Mapped[str]     = String(40)      # which engine/path
    tier:              Mapped[str]     = String(10)      # high | medium | low
    provider:          Mapped[str]     = String(20)      # anthropic | openai | ollama
    model:             Mapped[str]     = String(80)      # the real model used
    prompt_tokens:     Mapped[int]
    completion_tokens: Mapped[int]
    total_tokens:      Mapped[int]                       # stored, so SUMs need no arithmetic
    cost_usd:          Mapped[Decimal] = Numeric(12, 6)  # money is Numeric, never float
    price_version:     Mapped[str]     = String(20)      # which price snapshot set cost_usd
```

Two design points:

- **`cost_usd` is frozen at write time with its `price_version`.** A later rate change never
  rewrites old money — the ledger is a historical record, not a recompute.
- **It writes outside the caller's transaction.** `record_usage` opens its own short-lived session
  and commits immediately, and it *never raises*:

  ```python
  async def record_usage(user_id, call_type, tier, result) -> None:
      try:
          async with local_session() as db:
              await crud_llm_usage.create(db=db, object=LlmUsageCreateInternal(...))
      except Exception:
          logger.exception("Failed to record LLM usage ...")   # swallowed
  ```

  The tokens were spent whether or not the caller's business work commits, so the ledger-write must
  not be tied to the caller's transaction — and a ledger hiccup must never sink the user's actual
  reply. `shortcut:` a DB blip drops that one row with no outbox/retry — acceptable at MVP scale,
  upgrade to an outbox if lost rows ever matter for real invoicing.

### The cap gate — refuse *before* the call

The budget isn't just recorded, it's *enforced*, and the enforcement runs before the provider is
ever contacted:

```python
class BudgetExceededError(Exception): ...

# inside LlmService.complete(), before the provider call:
cap = settings.LLM_DAILY_TOKEN_CAP
if cap > 0 and await _tokens_used_today(user_id) >= cap:
    raise BudgetExceededError(f"user {user_id} reached the daily token cap ({cap})")
```

- `cap > 0` means a cap of `0` disables the gate (local Ollama runs are effectively free — zero
  cost — so you don't want to throttle dev).
- The check uses the same own-short-lived-session pattern as `record_usage`.
- **Refuse-at-cap, running work finishes.** New calls raise; a job already mid-flight completes.
  Callers catch `BudgetExceededError` and surface a clean "AI temporarily unavailable — daily limit
  reached," rather than a half-written reply or a silent dead "thinking…".

Reads are raw aggregation — one indexed `SUM/GROUP BY` over `llm_usage` per user per period
(`summarize_today`, `summarize_month`). No rollup tables until a real number says we need them.

## The through-line

All four services obey one rule that makes them safe to keep forever: **they store the shape of what
happened, never the content of it.** Ids, outcomes, counts, tiers, costs, prompt versions — the
receipt, not the transcript. That's what lets the decision and access logs be permanent and
append-only without becoming a second copy of the user's private life, and it's why "log everything"
was exactly the wrong instinct. The right instinct was *log the metadata of everything, and the
content of nothing.*

---

*Sources: `backend/src/app/models/{ai_decision_log,ai_access_audit,llm_usage}.py`,
`core/llm/{usage,service}.py`, `dumpbox/engine-review-fixes/engine-1-extraction.md`, global
`CLAUDE.md` (the four-logging-services rule).*
