# Feature 1.10.10.a — Redesign Loose-Ends Catch-up

Three small, independent fixes left over from the engine-review redesign. **Built immediately after
1.10.9.** None blocks other work; this is the "don't let them rot" slice.

- **Branch:** `feature/1.10.10.a-loose-ends` from **`feature/1.10.9-...`** (chain 1.10.8 → 1.10.9 → 1.10.10.a).
  Rebase onto `main` as the chain merges. (1.10.10 Notion runs in parallel off 1.10.8 — no overlap with this.)
- **Date:** 2026-12-01
- **Sources:** `engine-1-extraction.md` fixes **2, 4, 6**; the budget cap is **decoupled from the voided 1.11**.

---

## Fix A — Budget refuse-at-cap (engine-1 fix 4, enforcement half)

**Why it's here, not 1.11:** 1.14 built the token/cost *ledger* and left `usage_today` as "the forward hook
1.11's cap reads." The *cap* was designed inside the 1.11 grill round, which we voided as a misunderstanding.
The cap is an LLM-layer guardrail, not a prioritization feature, so it belongs with the ledger — here.

**The change (minimal — engine-1's locked default: "refuse at the cap, running work finishes"):**
- A per-user **daily token cap** checked in `LlmService.complete()` **before** the provider call: open a
  short session (same pattern as `record_usage`, so **no caller signature change**), read
  `usage_today(db, user_id)` (1.14), and if `used.tokens >= cap` raise a new `BudgetExceededError`.
- New config `LLM_DAILY_TOKEN_CAP: int` — **0 = disabled** (default; so local/Ollama dev isn't capped — the
  ledger counts Ollama tokens even though cost is \$0). Set a real value in production.
- **At the cap:**
  - **Background jobs** (extraction, briefing, Notion, synthesis) already wrap calls in try/except that
    log/retry — a `BudgetExceededError` is caught there and the work defers naturally (retries, then next
    local day the cap resets). *(No special handling this slice; a cleaner "defer to tomorrow" is a flagged
    refinement.)*
  - **Chat path** needs one graceful catch → a fixed "you've hit today's AI limit, try again tomorrow" reply
    (one `try/except` in the chat entry, like the other fixed-reply fallbacks).
- **Reuses:** `usage_today` (1.14); `record_usage`'s own-session pattern. **No new Redis counter** — the
  ledger SUM is the source. *shortcut: UTC-day grain via `usage_today`; upgrade to local-midnight (reuse
  `local_day_start_utc`) if a per-zone reset is wanted. shortcut: a SUM per call; add a Redis counter if that
  read cost ever bites.*
- **[proposed] calls to confirm:** (1) cap on **tokens** (per engine-1) not cost; (2) **UTC-day** reset (the
  coarse default 1.14 shipped); (3) **no briefing reserve** (the 1.11-era reserve is dropped as YAGNI — flag).
- **Self-check:** tests — over-cap raises `BudgetExceededError`; under-cap passes; cap=0 never triggers; the
  chat path returns the fixed reply instead of erroring.

## Fix B — HTML→text email fallback (engine-1 fix 2 / N-53)

- `core/integrations/gmail.py::_extract_body` reads only `text/plain`, so an HTML-only email reaches
  extraction with an **empty body** and its real requests are missed. **Fix:** when the plain-text body is
  empty, strip the HTML part to readable text and use that.
- **No HTML lib is installed** (checked `pyproject.toml`), so use **stdlib `html.parser.HTMLParser`** — a
  tiny tag-stripper that collects text nodes. No new dependency. *shortcut: stdlib stripping is basic (no
  table/list structure); add a real lib only if real emails turn out messy.*
- **Self-check:** a test email with only an HTML part yields non-empty text through `_extract_body`.

## Fix C — Eval sample runner (engine-1 fix 6)

- A standalone dev script (`backend/src/scripts/`, beside `create_first_user`) that feeds a few realistic
  sample inputs (an email, a chat message, a calendar event) through the **real** extraction engine (and,
  cheaply, onboarding synthesis) against **local Ollama**, and prints the extracted tasks/goals for Tola to
  read and judge. **Not** a scored golden-set harness. Most useful right now for eyeballing the rebuilt
  engines (1.10.8/1.10.9) against a real model.
- Env-gated like `test_ollama_tool_smoke.py` (skips/exits cleanly if Ollama is unreachable); samples inline
  in the script. No unit test (it *is* the check).

---

## Four logging services (CLAUDE.md)

This feature **completes service #4 (LLM budget — the enforcement half)**; the ledger/capture is 1.14. The
cap check itself makes **no AI call**, and Fixes B/C add no new model call (B is pre-LLM; C reuses existing
engines). So #1 decision-log, #2 redaction, #3 access-audit are **unchanged / N/A** here.

## Slices (read-along; each: ruff + mypy baseline + full pytest)

1. **Budget cap** (Fix A) — the `complete()` gate + `BudgetExceededError` + config + chat fallback + tests.
2. **HTML→text** (Fix B) — the `_extract_body` fallback + test.
3. **Eval runner** (Fix C) — the dev script.

(Independent; order is by value. Fix A is the only non-trivial one.)

## Risks / notes

- **The cap is latent on local dev** (cap=0 / Ollama \$0) — it won't actually gate anything until a real
  provider + a configured limit. That's intended (it's a production guardrail); tests exercise it with the
  cap forced on.
- **`BudgetExceededError` from `complete()`** reaches every caller — the audit is: background jobs already
  catch-and-log (safe); only the chat path needs the explicit fixed-reply catch (slice 1 covers it). Grep
  confirms no caller treats a `complete()` raise as fatal-uncaught beyond the chat reply.
- Live Gmail (Fix B) stays mock-tested (N-14/N-22, no real creds); the test uses a crafted HTML payload.
