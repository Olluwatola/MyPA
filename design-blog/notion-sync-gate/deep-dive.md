# The Notion sync gate, in full

*Technical deep-dive · MyPA design blog*

This is the companion to the [narrative](narrative.md). It assumes you've read that — here we get
into the state model, the three stages, the batched classification call, the write path, and the
1.10.10 rebuild that folded two engines into one.

## The constraint

Notion is a mutable document store with an at-most-once webhook. Three facts drive every decision:

1. **`page.content_updated` carries no diff.** Notion debounces a burst of rapid edits into a single
   event, and the payload tells you *a page* changed, not *which blocks* or *how*. You have to
   compute the diff yourself.
2. **Model calls are the dominant cost** — in latency and in money. The design target is "classify
   as few blocks as possible," not "classify blocks quickly."
3. **Webhooks can be lost.** Delivery is at-most-once with retries over roughly 24h. Anything that
   assumes perfect delivery is wrong.

Everything below is a consequence of those three.

## The watermark: what we persist per block

We keep exactly one row per tracked block, `notion_block_sync`:

| column | purpose |
|---|---|
| `user_id`, `notion_block_id` | identity; `UNIQUE (user_id, notion_block_id)` |
| `notion_page_id` | for page-scoped reconciliation; secondary index `(user_id, notion_page_id)` |
| `last_edited_time` | last `last_edited_time` we saw for this block — **stage 1** |
| `content_fingerprint` | SimHash of the last text we saw — **stage 2** |
| `clarification_requested_at` | nullable; set when we asked the user about this block |

Note what's *not* here: **the block's text.** We never persist raw Notion content anywhere — only the
watermark, a distilled summary, and an embedding. The fingerprint is a lossy digest, enough to detect
the next meaningful change without retaining a copy of the user's notes. That's a privacy requirement,
not an optimization.

Links to the actionable items a block produced live in a separate table, `notion_block_link` —
zero-or-more rows per block, one per task/goal it resolved to:

```
notion_block_link(user_id, notion_block_id, item_type /* task|goal */, item_id)
  index  (user_id, notion_block_id)
  unique (user_id, item_type, item_id)
```

`item_id` is app-resolved, not a real FK — tasks and goals are separate tables (a deliberate choice;
that's its own post). Keeping the block↔item relationship in its own table, rather than a
`notion_block_id` column on tasks and goals, is what makes duplicate-avoidance fall out for free: a
block with existing links only ever *updates/extends/prunes* its link rows — it never diffs against
the whole task list, and never blind-creates.

## Stage 1 — timestamp (free, no fetch)

For each block in the event, compare its `last_edited_time` to the stored one. Unchanged → stop.
Nothing fetched, nothing compared. On a `page.content_updated` event most blocks die here, because a
page-level event fires even when a single unrelated paragraph changed.

The one path that skips stage 1 is `page.created`: a brand-new page has no prior state to diff
against, so we fetch all blocks and go straight to classification (see the new-page path below).

## Stage 2 — SimHash fingerprint (cheap, no model)

Blocks that passed stage 1 did change — but "changed" ≠ "changed meaningfully." We compute a SimHash
of the new text and compare its Hamming distance to the stored fingerprint.

Why SimHash and not a plain hash: a cryptographic hash answers "identical?" (always *no* after any
edit) and nothing else. SimHash maps similar text to similar bit vectors, so the *distance* between
two fingerprints tracks how different the text actually is. A typo fix lands under the threshold; a
rewritten line lands over it. Below threshold → refresh the fingerprint + `last_edited_time`, stop,
**no model call.**

We deliberately started the trivial-edit cutoff **lenient** — only very obviously tiny edits
(punctuation, capitalization, a character or two) are skipped. The failure modes aren't symmetric:
an over-eager cutoff *silently drops a real edit*, which is a correctness bug the user never sees;
a too-lenient cutoff just spends a few extra model calls. Start safe, tune the threshold down against
real edit distributions later. (That threshold still has no principled default — it's one of several
tracked LLM-judgment thresholds in `open-items.md`.)

## Stage 3 — classification (the expensive step, batched)

Only confirmed-meaningful blocks reach the model. Two prompts, by block state:

- **Fresh block (no existing links):** classify into zero-or-more items — task / short-term goal /
  long-term goal, each with inferred `urgency` and `effort_level` — or **`insufficient_context`** (it
  reads as actionable but can't be attributed to anything). Before escalating `insufficient_context`
  to a real clarifying question, we first try to resolve it against the user's existing goals; we only
  ask when more than one goal is a plausible home. A wrong silent guess files a task under the wrong
  project where it's never seen — one question is cheaper than that.
- **Anchored block (has existing links):** the prompt gets the linked items' *current* titles and
  asks, per item, whether the edit leaves it unchanged, updates it, or means it no longer applies —
  plus whether the edit introduces anything new.

The batching rule is the cost lever: **all blocks that reach stage 3 within one event are classified
in a single call**, with full-page context that we already hold from the fetch stage 1 forced. Page
context is paid for **once per event**, never once per block.

## Context: summarize once per event (the 1.10.10 fix)

The original engine re-rendered and re-sent the full page text *inside each block's* processing —
`_render_full_page_text(full_page_blocks)` per block. A ten-changed-block page paid for its context
ten times. The 1.10.10 rebuild moved that to the event boundary: render + clamp the page **once** in
the job (`process_notion_content_updated` / `reconcile` / the new-page loop), then thread a ready
`page_context: str` down into each `process_changed_block`.

The clamp reuses `clamp_item` from the chat context code — it already does "keep the head + tail,
summarize the middle when over a token budget." We just parametrized its `max_tokens` so Notion can
pass a larger `NOTION_MAX_PAGE_TOKENS` than chat uses. (One honest wart: `clamp_item`'s own summary
sub-call is attributed `call_type="conversation"` in the budget ledger, a minor mislabel on Notion's
summarize — flagged, not worth widening a shared helper to fix.)

## The new-page path, folded in (1.10.10)

`page.created` used to be a *separate* engine — its own chunking, parallel extraction, and
embedding-based dedup. The rebuild deleted all of it and made the new-page path a plain loop over the
**same** per-block classifier used by edits:

- Items-only: on a brand-new page, `insufficient_context` is treated as not-actionable (a new page
  never fires a clarification), preserving the old behavior.
- A cheap `_is_actionable_candidate(block)` pre-filter runs **before** the model: empty blocks and
  structural/media types (`divider`, `heading_1/2/3`, `image`, `file`, `video`, `bookmark`,
  `equation`, …) are skipped. Skipped blocks **still get a watermark**, so a later real edit to them
  is seen.
- Per-block calls run in parallel (`asyncio.gather`); each block persists its items and writes its
  watermark; a block with no items still gets a watermark.

`shortcut:` a task written *as a heading* on a fresh page is skipped by the pre-filter; upgrade if
users report missed heading-tasks. We also dropped the old `NOTION_MAX_CHUNKS_PER_PAGE` ceiling —
the pre-filter plus summarize are the accepted mitigations, so a genuinely huge page just runs many
parallel calls once, on first connect, and never again.

Note the deliberate asymmetry: the pre-filter runs **only on the new-page path.** The edit path's
3-stage gate already filters trivial changes, so a block-type pre-filter there would be redundant.

## The fallback: gated, just-in-time, never a sweep

Lost webhooks are handled by reconciliation that refuses to be a cron sweep:

1. **Active-user gate** — only tenants active in some channel within a rolling 30-day window are
   eligible at all. A dormant account is reconciled zero times.
2. **Just-in-time** — eligible pages are re-fetched/diffed only immediately before that tenant's
   briefing generation or a Scouring evaluation — work we were about to do for them anyway.
3. **Wake resync** — a tenant returning after dormancy gets one on-demand reconciliation.

Reconciliation runs the exact same 3-stage gate; it's not a second code path, just a different
trigger.

## The write path: check-before-write

Writes are bidirectional and idempotent by construction:

- Tag a block with a visible task-id when one of its linked tasks is offered as a Scouring option;
  remove the tag if not chosen, keep it durable if chosen.
- Convert a plain list item to a to-do block (add a checkbox) the first time it's tagged, so
  completion sync has something to reconcile against.
- **Completion sync is block-level**, because Notion's checkbox is block-level. A block resolving to
  multiple items is only checked when *all* linked items are done; checking it in Notion marks *all*
  linked items done. No way to represent partial completion with one checkbox — an accepted
  simplification, not a bug.

Every write reads current state first and only acts on a real delta, so our own writes don't
re-trigger the gate into a loop.

## Auditability (the four logging services)

Because MyPA treats "why did you do that?" as a product requirement, the classification engine wires
the audit services that apply to it:

- **Decision log (`ai_decision_log`)** — one row per classification call, carrying
  `prompt_version = NOTION_CLASSIFICATION_PROMPT_VERSION`, the mode (`fresh|anchored|new_page`),
  block id, outcome, and items-created count. Metadata only — no block text. (The rebuild made
  `conversation_id` nullable, since a Notion classification has no conversation — a migration shared
  across several engine rebuilds.)
- **Access audit (`ai_access_audit`)** — one row per *page read* (not per block):
  `actor="notion_classification"`, `source_type="notion"`, `source_id=UUID(page_id)`. Notion page ids
  parse as UUIDs; a non-UUID id would be stored as `None` rather than crash.
- **Redaction audit** — N/A here; there's no de-identification step on this path.
- **Budget** — already covered: both classifiers call `complete` → `record_usage` with
  `call_type="notion_classification"`, so spend counts against the org's daily cap for free.

Prompt versioning is what makes the decision log *useful*: every classification traces back to the
exact prompt that produced it, so a regression after a prompt change is attributable rather than
mysterious.

## What this design buys you

- The expensive step runs on a tiny fraction of edit events; stages 1 and 2 are free/cheap and kill
  the rest.
- Context cost is O(events), not O(changed blocks).
- No polling; a dormant tenant costs nothing; lost webhooks are caught JIT.
- Duplicate-avoidance and loop-avoidance both fall out of the data model + check-before-write, rather
  than being special-cased.
- Every classification is attributable to a prompt version and leaves an access trail — without ever
  persisting the user's raw notes.

The whole thing is one idea applied repeatedly: **do the cheapest possible work that lets you avoid
the expensive work**, and when you can't avoid it, pay for it exactly once.

---

*Sources: `project-manager/project-context.md` §6, `decisions-log.md` (2026-08-28 Notion rows),
`.claude/plans/feature-1.10.10-notion-classification.md`.*
