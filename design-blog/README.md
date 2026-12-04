# MyPA Design Blog

Design writing mined from the project-manager office (`project-manager/decisions-log.md`,
`session-notes.md`, `phase-tracker.md`, `open-items.md`, `project-context.md`). Each topic is a
real design decision we made while building MyPA — an AI-native personal assistant — written up as
engineering/system-design posts.

Each topic gets **two posts**:

- **`narrative.md`** — the portfolio narrative: the problem, how we reasoned about it, the decision
  and why. Readable by a non-specialist. ~900–1200 words.
- **`deep-dive.md`** — the technical deep-dive: the design in full, schema/code, trade-offs, and
  what we deliberately deferred. ~1800–2200 words.

---

## Topic backlog

Status: ✅ written · ✍️ in progress · 🔲 queued

### System design

| # | Topic | Folder | Status |
|---|---|---|---|
| 1 | **Notion 3-stage sync gate** — timestamp → SimHash fingerprint → batched LLM classification; event-driven not polled; JIT fallback; check-before-write | [`notion-sync-gate/`](notion-sync-gate/) | ✍️ |
| 2 | **SSE + Redis pub/sub chat** — why SSE over WebSockets, `Last-Event-ID` replay, DB as source of truth, the two-process publish bridge, the split-brain debug | `sse-redis-chat/` | 🔲 |
| 3 | **Background-everything with ARQ** — every LLM/third-party call is a job so the request path never blocks | `background-jobs/` | 🔲 |
| 4 | **Multitenancy by construction** — `user_id` scoping enforced in the CRUD layer, not per-handler; zero cross-tenant addressability as a hard requirement | `multitenancy/` | 🔲 |
| 5 | **Event-driven, never polled + JIT fallback** — the Notion read path's refusal to sweep on a timer, and the 30-day active-user gate as the safety net | `event-driven-jit/` | 🔲 |
| 6 | **Check-before-write idempotency** — how bidirectional Notion sync (tagging, completion) avoids update loops | `idempotent-sync/` | 🔲 |
| 7 | **Onboarding synthesis in the background** — decoupling "can use the app" (`onboarding_completed_at`) from "synthesis finished" (`onboarding_status`) | `background-onboarding/` | 🔲 |
| 8 | **Tasks vs. goals: separate tables, not merged** — resisting the premature-abstraction pull | `tasks-vs-goals/` | 🔲 |
| 9 | **Template-pinning war story** — pinning `fastapi-boilerplate` to `v0.17.0` after an upstream rewrite silently changed the whole architecture | `template-pinning/` | 🔲 |

### AI design

| # | Topic | Folder | Status |
|---|---|---|---|
| 10 | **The confidence-gating pattern** — silent-proceed vs. one targeted question with 2–3 concrete options; the product's central AI mechanic, applied everywhere | `confidence-gating/` | 🔲 |
| 11 | **LLM provider tiering** — tier = cost/quality band, not a vendor; one call swaps the backing model; the Gemini `thought_signature` round-trip war story | `provider-tiering/` | 🔲 |
| 12 | **Memory extraction built for Phase 2** — persist the full extraction record (entities/relationships/goals) but only *use* summary+embedding+tasks now; backfill a knowledge graph later without reprocessing raw history | `memory-extraction/` | 🔲 |
| 13 | **The four AI audit services** — decision log, redaction audit, PHI/PII access audit, LLM budget; making "why did you do that?" answerable after the fact | [`ai-audit-services/`](ai-audit-services/) | ✅ |
| 13a | **One permission principle** — every agent acts only with the acting user's permissions, over their own data; identity fixed by the harness, tools scoped by construction | [`permission-principle/`](permission-principle/) | ✅ |
| 13b | **Grounded/clickable references as anti-hallucination** — every briefing claim must name a real owned item; code validates the model's citations against the known input and drops invented ones (also the deep-link feature) | [`grounded-references/`](grounded-references/) | ✅ |
| 14 | **Intake router + ReAct agent** — a cheap classifier routes each turn (simple / agent / plan) before any tool-capable model runs; tools are on-demand, not a mandatory per-turn pass | `intake-router/` | 🔲 |
| 15 | **"Insufficient context" as a third outcome** — beyond actionable/not-actionable, a classification can admit it can't attribute the content, and resolve via goal-retrieval before escalating | `insufficient-context/` | 🔲 |
| 16 | **Prompt versioning + decision-log traceability** — every classification traces back to the exact prompt version that produced it | `prompt-versioning/` | 🔲 |
| 17 | **Capture the signal now, learn the pattern later** — Phase 1 stores every confidence correction as a raw decision record; Phase 3 is what mines it | `signal-capture/` | 🔲 |

---

*Posts are written from the decisions-log and session-notes; where a design later changed (e.g. the
1.10.10 Notion classification rebuild), the post reflects the current state and notes what moved.*
