# Feature 1.10.10 — Notion Classification Rebuild (engine #4, absorbs #5)

- **Branch:** `feature/1.10.10-notion-classification` from **`feature/1.10.8-memory-extraction-debounce`** (`635482d`) — it needs `ai_access_audit` + the audit-writing pattern (1.10.8) and `record_usage` (1.14), none of which are on `main` yet. **Rebase onto `main` once 1.10.8 merges.**
- **Date:** 2026-12-01
- **Spec source:** `dumpbox/engine-review-fixes/engine-4-notion-classification.md` + `engine-5-notion-initial-extraction.md` (the #5 fold).
- **Scope settled with Tola (2026-12-01, interrupts):** pre-filter skips **empty/divider/heading/media on the new-page path only**; **no hard huge-page ceiling** — the pre-filter + summarize are the designed mitigations (per the engine-5 review's accepted trade-off), so #5's `NOTION_MAX_CHUNKS_PER_PAGE` flag-and-skip is **removed**.

---

## §1 — What this is

Engine #4 classifies a changed Notion block into tasks/goals (one `high`-tier call per block, after a
3-stage gate). The review found it **largely healthy** — already multi-item/batch, already has an
ask-when-unsure (`insufficient_context`) escalation. Three things to do:

1. **Fold engine #5 in** — the `page.created` (new-page) path reuses #4's per-block classifier instead of
   its own separate chunking/parallel/embedding-dedup engine. **No prompt change to #4.**
2. **Context (N-52):** summarize an oversized page, computed **once per edit/page event** and reused across
   its blocks, instead of re-sending the full page per block.
3. **Prompt versioning (D-11)** + wire the **decision log + access audit** (the two of the four logging
   services this engine owns).

**Already done, reused as-is:** `classify_fresh_block`/`reclassify_anchored_block` already thread
`user_id` + `call_type="notion_classification"`, so **1.14 budget capture needs nothing**. `clamp_item`
(context.py) already does the exact "head + summarized-middle + tail" the N-52 fix calls for.
`ai_access_audit` (1.10.8) + `ai_decision_log` (1.10.7) + their CRUDs exist.

---

## §2 — Context: summarize-oversized-page, once per event (fix 1, §-review 4/6)

- **Reuse `clamp_item`** ([context.py](../../backend/src/app/core/llm/context.py)) — it already keeps head+tail
  and summarizes the middle when over budget. Parametrize it: `clamp_item(text, user_id, max_tokens=
  settings.CHAT_MAX_ITEM_TOKENS)` so Notion can pass a larger `NOTION_MAX_PAGE_TOKENS`. (Its summary call is
  `call_type="conversation"`; acceptable for a summarize sub-call — flag, don't widen `clamp_item` further.)
- **Compute the page text once per event, thread it in.** Today [edit_gate.py:214](../../backend/src/app/core/notion/edit_gate.py#L214)
  calls `_render_full_page_text(full_page_blocks)` **inside each block's** `process_changed_block`. Move the
  render + `clamp_item` to the **event** boundary (`process_notion_content_updated` / `reconcile_notion_connection`
  in jobs.py, and the new-page loop) and pass the ready `page_context: str` down into `process_changed_block`.
  So one summarize per edit/page event, reused across every block — the fix's whole point.
- `NOTION_MAX_PAGE_TOKENS` new config.

## §3 — Prompt versioning (fix 2, D-11)

`NOTION_CLASSIFICATION_PROMPT_VERSION` constant beside the two system prompts (one version bumped when
either the fresh or anchored prompt changes — same single-constant shape as `EXTRACTION_PROMPT_VERSION`).
Stored on the `ai_decision_log` row per call (§5) — no new column on the Notion tables (there is no
per-call output record there; the decision-log row is where a classification traces to its prompt).

## §4 — Fold #5: new-page path = per-block #4 + pre-filter

- **Rewrite `run_initial_extraction`** ([initial_extraction.py](../../backend/src/app/core/notion/initial_extraction.py))
  as a per-block loop over `classify_fresh_block`, **items-only** (treat `insufficient_context` as
  not-actionable — a brand-new page never fires clarification, keeping #5's behaviour), reusing §2's
  summarized `page_context`. Run the per-block calls in parallel (`asyncio.gather`, as #5 did). Persist +
  `_write_watermark` per block (both kept). Blocks with no items still get a watermark (kept).
- **New-page pre-filter** (Tola: empty/divider/heading/media, new-page only): a cheap
  `_is_actionable_candidate(block) -> bool` skipping blocks with empty `plain_text` or `type` in
  {`divider`, `heading_1/2/3`, `image`, `file`, `video`, `bookmark`, `equation`, …} **before** the high-tier
  call. Skipped blocks still get a watermark (so a later real edit is seen). **shortcut: a task written as a
  heading is skipped; upgrade if users report missed heading-tasks.**
- **Delete** `core/llm/notion_initial_extraction.py` (the #5 engine: `extract_chunk`,
  `NotionChunkExtractionResult`, `NotionChunkExtractedItem`), `core/notion/chunking.py` (`chunk_blocks`),
  `run_initial_extraction`'s embedding dedup (`_dedup_items`) and its oversized-chunk guard
  (`_flag_oversized_page`, `NOTION_MAX_CHUNKS_PER_PAGE`, `NOTION_DEDUP_SIMILARITY_THRESHOLD`). `embed_text` /
  `cosine_similarity` stay (used elsewhere) — only their use here goes.
- The edit path (`process_notion_content_updated`, `reconcile`) is unchanged except it now receives the
  pre-summarized `page_context` (§2); its 3-stage gate already filters trivial edits, so **no block-type
  pre-filter there** (Tola).

## §5 — The four logging services (CLAUDE.md mandate)

1. **Decision log (`ai_decision_log`)** — built (1.10.7). **Generalize:** `conversation_id` is currently
   `NOT NULL`; make it **nullable** (model `UUID | None` + `CreateInternal` optional + migration
   `ALTER COLUMN DROP NOT NULL`) — Notion classification has no conversation. Then write **one row per
   classification call**: `prompt_version=NOTION_CLASSIFICATION_PROMPT_VERSION`, `steps=1`, `verified=False`,
   `tools=[{"engine":"notion_classification","mode":"fresh|anchored|new_page","block_id":…,"outcome":…,
   "items_created":N}]` (metadata only). **This nullable change is shared** with 1.10.9/1.10.11/1.10.12/1.10.13
   — see §7.
2. **Redaction audit** — **N/A** (no de-identification step).
3. **Access audit (`ai_access_audit`)** — built (1.10.8), **no schema change** (`source_id` is a nullable
   UUID and Notion page ids *are* UUIDs). Write **one row per page read** (not per block):
   `actor="notion_classification"`, `source_type="notion"`, `source_id=UUID(page_id)`,
   `purpose="notion_classification"`, at each `fetch_all_blocks_recursive` site (new-page job, edit job,
   reconcile).
4. **Budget** — already handled: both classifiers call `complete` → `record_usage` (1.14) with
   `call_type="notion_classification"`. Nothing new.

Write points: the decision-log row goes in the classification handlers (`_handle_fresh_classification` /
`_handle_anchored_classification` / the new-page loop), after persist. The access-audit row goes once per
page fetch — a small `record_notion_page_access(db, user_id, page_id)` helper.

---

## §6 — Slices (read-along; each: ruff + mypy baseline + full pytest + a live check where possible)

1. **Context + versioning.** Parametrize `clamp_item` (`max_tokens`) + `NOTION_MAX_PAGE_TOKENS`; compute the
   summarized `page_context` once per event in jobs.py and thread it through `process_changed_block`;
   `NOTION_CLASSIFICATION_PROMPT_VERSION`. Edit path only so far. Tests: one summarize per multi-block event
   (not per block); oversized page is clamped.
2. **Fold #5 + new-page pre-filter.** Rewrite `run_initial_extraction` as the per-block #4 loop (items-only)
   + `_is_actionable_candidate` pre-filter, reusing slice-1's `page_context`; delete the #5 engine /
   chunking / dedup / chunk-ceiling. Tests: a new page creates items per block; headings/dividers/empty are
   skipped but watermarked; `insufficient_context` on a new page is a no-op (no clarification). Live: a
   real Ollama new-page run over a small fixture page.
3. **Audit wiring.** `ai_decision_log.conversation_id` nullable (migration); write decision-log rows per
   classification + access-audit rows per page read. Tests: a fresh/anchored/new-page classification each
   leaves one decision-log row (right prompt_version, mode, counts) and the page read leaves one
   access-audit row, no content. Live DB check with 1.10.8's still-outstanding smokes (same migration chain).

(Slices 1 and 3 both touch `ai_decision_log`/config lightly; kept separate for reviewability.)

---

## §7 — Parallel-build & coordination (answers "can this run parallel")

- **Independent path:** 1.10.10 is almost entirely the Notion files — it parallelizes cleanly with **1.10.9
  (onboarding synthesis)** and with frontend **F1.7/F1.8** (different codebase, zero overlap).
- **The one shared seam:** `ai_decision_log.conversation_id → nullable` (§5.1). **Every** engine rebuild
  that writes a decision-log row without a conversation — 1.10.9, 1.10.11, 1.10.12, 1.10.13 — needs the same
  change. **Whichever lands first owns that migration; the rest reuse it.** Two of them racing a migration on
  that one table is the only real conflict to avoid.
- **Branch base:** all these rebuilds want `ai_access_audit` (1.10.8) + `record_usage` (1.14), so until
  1.10.8 merges they branch off 1.10.8 and rebase onto `main` after. Merging 1.10.8 first makes the whole
  set cleaner.
- **Do not pair with:** 1.11 (needs a full replan) or 1.10.12/1.10.13 (blocked on 1.10.11's preference
  memory, N-60).

## §8 — Risks / notes

- **`clamp_item` summary attribution** is `call_type="conversation"` (it's a shared helper) — a minor
  mis-label on Notion's summary sub-call; flagged, not worth widening the helper.
- **Pre-filter skips heading-tasks** (§4) — accepted per Tola; shortcut-commented.
- **No huge-page ceiling** (Tola) — a genuinely huge page runs many parallel high-tier calls once on first
  connect; the pre-filter cuts non-actionable blocks, and the engine-5 review accepted the rest.
- **Notion page id as UUID** — `source_id=UUID(page_id)`; Notion ids parse as UUIDs (dashed or 32-hex). If a
  non-UUID id ever appears, pass `None` (nullable) rather than crash.
- **Live Notion path** stays mock-tested (N-24, no real Notion creds); the live checks here exercise the
  classifier against Ollama with fixture blocks, not a real webhook.
