# MyPA

**An AI-native, multitenant personal assistant that remembers your context, forms
hypotheses about what matters right now, and resolves uncertainty through short,
targeted questions — rather than deciding unilaterally or dumping open-ended
prompts on you.**

It's not a passive chatbot. MyPA ingests your email, calendar, and Notion, keeps a
long-term semantic memory of everything that's happened, and delivers a daily
briefing plus confidence-gated "interrupts" across in-app chat and Telegram — the
same reasoning pipeline behind every channel.

This repo is a monorepo for the full product: a FastAPI backend and a Next.js
frontend.

---

## The core loop

```
Email, Calendar (OAuth)   Notion (webhook + gated JIT fallback)   Telegram   In-app Chat
        │                          │                          │              │
        ▼                          ▼                          ▼              ▼
                          Memory Extraction Layer
                             │                  │
                             ▼                  ▼
                    Relational (Postgres)   Vector (pgvector)
                             │                  │
                             └────────┬─────────┘
                                      ▼
                            Reasoning / LLM Layer
                                      │
                ┌─────────────────────┼─────────────────────┐
                ▼                     ▼                     ▼
        Briefing + Interrupt   Free-Time Suggestion    Chat replies /
        Engine                 Engine ("Scouring")      Task & Goal CRUD
                │                     │
                │                     ├──► Calendar (create event on selection)
                │                     └──► Notion (tag write / completion sync)
                ▼                     ▼
        In-app Chat UI         Telegram (outbound send)
```

Every ingested item — a chat turn, an email, a calendar event, a Notion block — is
distilled into one structured record (`summary · entities · relationships · goals ·
preferences · tasks · embedding`). Phase 1 actively uses `summary`+`embedding`
(retrieval) and `tasks` (task creation); the rest is persisted but unused — on
purpose, so Phase 2 can backfill a knowledge graph from history without
reprocessing anything.

---

## AI agent design

The parts that make this an *agent*, not a wrapper over a chat endpoint.

- **Confidence-gating — the central mechanic.** On every inference, the assistant
  scores its own confidence. **High** (clear precedent in memory) → it states the
  inference and proceeds silently, no blocking question. **Low/medium** (plausible
  competing paths) → it asks **one** targeted question with 2–3 concrete options,
  never open-ended. The same pattern governs interrupts, task/goal extraction, and
  Notion classification. Notion adds a third outcome — *insufficient context* —
  resolved against existing goals before it ever escalates to a question.

- **Tiered, provider-agnostic LLM layer.** Callers ask for a quality/cost **tier**
  (`high` / `medium` / `low`) — never a specific model. Each tier is bound to a
  concrete provider+model in config, resolved once at startup. Defaults are
  genuinely mixed across vendors (Claude Opus / GPT-5-mini / a local Llama), so the
  abstraction is provider-agnostic *in practice*, not just in theory. Hand-rolled
  `httpx` (no vendor SDK), retry only on HTTP 429 (a billable POST is never
  blind-retried on an ambiguous 5xx), a separate validation-retry loop for
  malformed structure, and no silent tier-to-tier fallback.

- **Semantic long-term memory (RAG).** "Remember when we discussed X" is a pgvector
  cosine search over conversation/email/Notion summaries. Embeddings are scoped to
  exactly the data that grows unbounded — tasks and goals are a small per-user list
  read straight from the relational store, no similarity search needed.

- **Channel-agnostic reasoning.** One reply pipeline serves in-app chat and Telegram
  unchanged; a conversation model routes each turn to the right thread. A briefing,
  an interrupt, and a chat reply are all just typed messages in the same store.

- **Sticky user overrides.** A manual correction (urgency, effort, title) wins over
  every future re-inference — the assistant learns your call once, not per-event.

- **Onboarding synthesis.** A first-run pass over freshly ingested history runs a
  *separate* cross-item LLM call to propose goals, because per-item extraction is
  structurally blind to recurring themes.

- **Auditability by requirement.** Every assistant-initiated inference/action is
  logged with enough context to answer "why did you do that?" after the fact.

---

## System design

- **Multitenancy by construction.** Every user-data table carries `user_id`, and
  scoping is enforced at the CRUD layer — not left to each handler. Zero
  cross-tenant addressability is a hard requirement, not a target; no LLM prompt
  ever mixes context across tenants.

- **Notion's 3-stage edit gate.** A `page.content_updated` event carries no diff, so
  each block runs a strict escalating gate: **(1)** timestamp check (free, no
  fetch) → **(2)** SimHash fingerprint distance (hand-rolled, no dependency —
  distinguishes a typo from a rewrite) → **(3)** LLM classification. The ~99% of
  edits that are untouched or trivial never reach a model; blocks that do are
  classified together in one batched call, so full-page context is paid once per
  event.

- **Event-driven, with a gated just-in-time fallback.** Nothing polls on a timer.
  Webhooks drive reads; the reconciliation safety net (for missed webhook
  deliveries) only fires for tenants active within a rolling 30-day window, and only
  just ahead of their briefing or Scouring run. Dormant tenants cost nothing.

- **Push, not polling, for Google.** Gmail uses a Pub/Sub *pull* subscription (no
  public URL needed — a real local-dev win); Calendar uses `events.watch` webhooks.
  One renewal job handles both expiry and first-registration.

- **Separate tables over merged ones.** `tasks` and `goals` stay distinct so
  diverging fields (urgency is Task-only) keep their schema-level guarantees.
  Notion's change-detection state (`notion_block_sync`) is split from its
  block→item mapping (`notion_block_link`) because one block can resolve to many
  items — a column on Task/Goal couldn't represent that.

- **Everything slow is a background job.** ARQ (Redis-backed) runs briefing
  generation, interrupt evaluation, ingestion, Telegram delivery, Notion
  write-back, and Scouring — a slow LLM or third-party call never blocks the request
  path. Every bidirectional sync is check-before-write (idempotent), so write-back
  can't loop.

- **Distinct security boundaries.** OAuth tokens are Fernet-encrypted under their
  own key and module, separate from password hashing / JWT signing (different
  rotation story). Both webhooks validate their platform signature on every request.
  Raw Notion block text is **never** persisted — only distilled summaries and the
  minimal watermark needed for change detection.

- **Decoupled deployment.** Backend and frontend run as two independent processes
  behind a shared reverse proxy (`/api/*` → backend, `/*` → frontend) — independently
  deployable and restartable from day one. Real-time is one-way SSE
  (server→client), with replies over normal REST POST.

> **Design blog.** Several of the decisions above are written up at length in
> [`design-blog/`](design-blog/) — each topic as a portfolio narrative plus a technical
> deep-dive (the Notion 3-stage gate, the four AI audit services, the one permission
> principle, grounded references as anti-hallucination, and more). See its
> [README](design-blog/README.md) for the full topic list.

---

## Architecture

| Layer | Choice |
|---|---|
| **API** | FastAPI, versioned routers (`api/v1/`), function-based handlers, `response_model` + explicit status codes |
| **Relational** | PostgreSQL, async SQLAlchemy 2.0, Alembic, UUID/Timestamp/SoftDelete mixins |
| **Vector** | `pgvector` on the *same* Postgres instance (no separate vector infra until scale proves the need) |
| **CRUD** | FastCRUD, one scoped instance per model |
| **Auth** | JWT HS256, short-lived access token + HttpOnly refresh cookie, DB token-blacklist |
| **Background jobs** | ARQ (Redis) |
| **Cache** | `redis.asyncio` |
| **LLM** | Dedicated tiered `core/` service (see above) |
| **Frontend** | Next.js (App Router) + TypeScript + Tailwind + shadcn/ui; TanStack Query; FullCalendar; SSE for push; access token in-memory only |

```
backend/           FastAPI backend (see backend/README.md)
web/               Next.js frontend
```

> `dumpbox/` (product PRDs) and `project-manager/` (the running decisions log, phase
> tracker, and design system) are gitignored on purpose — they're this machine's
> working docs, not product code.

---

## Status & roadmap

**Phase 1 — Semantic-Memory MVP** (in progress). Auth & multitenancy, the tiered
LLM + memory system, Google email/calendar ingestion, onboarding, Telegram, Notion
ingestion + bidirectional sync, task & goal tracking, and the morning briefing are
all built and verified against a real local Postgres; the Next.js chat frontend
(feed, settings, SSE) is complete. Several live third-party paths (real LLM keys,
live Google/Notion/Telegram credentials) are still exercised by mocked tests only.

- **Phase 2 — Relationship Engine:** a graph DB populated by replaying the
  already-stored entities/relationships (no reprocessing), plus more integrations and
  channels.
- **Phase 3 — Decision-Pattern Learning:** decision history mined for recurring
  patterns to raise confidence scores and cut interrupt frequency over time.

Both are deliberately out of scope until Phase 1 usage justifies the complexity.

---

## Getting started

```bash
cd backend
uv sync
cp src/.env.example src/.env
docker compose up -d
cd src && alembic upgrade head && cd ..
uv run uvicorn src.app.main:app --reload
```

See [backend/README.md](backend/README.md) for the full stack, configuration, and
layout.
