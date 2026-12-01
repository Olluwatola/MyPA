"""Initial-extraction orchestrator (`page.created` / new-page path).

Feature 1.10.10 folds engine #5 into #4: instead of a separate chunk/parallel/embedding-dedup
engine, a new page reuses #4's per-block `classify_fresh_block` — one high-tier call per actionable
block, in parallel, over the page text summarized **once** (N-52). It runs **items-only**: a
brand-new page never fires clarification, so `insufficient_context` is treated as not-actionable
(keeping #5's behaviour). A cheap block-type pre-filter skips the obviously non-actionable blocks
(empty / divider / heading / media) before spending a high-tier call; skipped and no-item blocks
still get a watermark, so a later real edit on them is seen by the edit path's stage-1 gate.
"""

import asyncio
import uuid as uuid_pkg

from sqlalchemy.ext.asyncio import AsyncSession

from ...crud.crud_notion_block_sync import crud_notion_block_sync
from ...schemas.notion_block_sync import NotionBlockSyncCreateInternal
from ..config import settings
from ..goals.context import load_open_goals
from ..llm.context import clamp_item
from ..llm.notion_classification import classify_fresh_block
from ..logger import logging
from .audit import record_notion_classification_decision, record_notion_page_access
from .client import NotionBlock, fetch_all_blocks_recursive
from .edit_gate import item_to_create_action, render_full_page_text
from .persistence import persist_notion_block_outcome
from .simhash import compute_simhash

logger = logging.getLogger(__name__)

# Block types that never carry an actionable commitment — skipped before the high-tier call on the
# new-page path only (the edit path's 3-stage gate already filters trivial changes, so no pre-filter
# there). shortcut: a task written AS a heading is skipped; upgrade if users report missed heading-tasks.
_NON_ACTIONABLE_TYPES = frozenset(
    {"divider", "heading_1", "heading_2", "heading_3", "image", "file", "video", "bookmark", "equation"}
)


def _is_actionable_candidate(block: NotionBlock) -> bool:
    return bool(block.plain_text.strip()) and block.type not in _NON_ACTIONABLE_TYPES


async def run_initial_extraction(db: AsyncSession, user_id: uuid_pkg.UUID, access_token: str, page_id: str) -> None:
    blocks = await fetch_all_blocks_recursive(access_token, page_id)
    await record_notion_page_access(db, user_id, page_id)  # one access-audit row per page read (§5.3)
    if not blocks:
        return

    # Summarized once per page (N-52), reused across every block's classification call.
    page_context = await clamp_item(
        render_full_page_text(blocks), user_id, max_tokens=settings.NOTION_MAX_PAGE_TOKENS
    )
    # Loaded once per page, so a confident task can be linked to one of them. A goal created from this
    # same page can't be linked (it doesn't exist yet) — open item N-29.
    open_goals = await load_open_goals(db, user_id)

    candidates = [block for block in blocks if _is_actionable_candidate(block)]
    results = await asyncio.gather(
        *(classify_fresh_block(user_id, page_context, block, open_goals) for block in candidates),
        return_exceptions=True,
    )

    classified_ids: set[str] = set()
    for block, result in zip(candidates, results, strict=True):
        if isinstance(result, BaseException):
            logger.error(
                f"Notion new-page classification failed for block {block.id} on page {page_id}", exc_info=result
            )
            continue
        classified_ids.add(block.id)
        # Items-only: a new page never escalates — insufficient_context is treated as not-actionable.
        actions = (
            [item_to_create_action(item, open_goals) for item in result.items]
            if result.outcome == "actionable"
            else []
        )
        try:
            await persist_notion_block_outcome(db, user_id, block.id, page_id, result.summary, actions)
            await _write_watermark(db, user_id, page_id, block)
            await record_notion_classification_decision(
                db, user_id, mode="new_page", block_id=block.id, outcome=result.outcome, items_created=len(actions)
            )
        except Exception:
            logger.exception(f"Failed to persist Notion initial-extraction outcome for block {block.id}")
            continue

    # Every block NOT successfully classified (pre-filtered, or its call errored) still gets a
    # watermark, so the edit path treats its next real edit as a known block, not a brand-new one.
    for block in blocks:
        if block.id not in classified_ids:
            try:
                await _write_watermark(db, user_id, page_id, block)
            except Exception:
                logger.exception(f"Failed to write initial watermark for block {block.id}")
                continue


async def _write_watermark(db: AsyncSession, user_id: uuid_pkg.UUID, page_id: str, block: NotionBlock) -> None:
    """`page_id` is always the top-level shared page — passed down explicitly rather than derived from
    `block.parent`, since a nested block's own `parent` is its immediate containing block, not the page
    (see `notion_block_sync`'s `(user_id, notion_page_id)` index, which reconciliation needs to pull
    every tracked block for ONE PAGE, not one immediate-parent block)."""
    existing = await crud_notion_block_sync.get(db=db, user_id=user_id, notion_block_id=block.id)
    fingerprint = compute_simhash(block.plain_text)
    if existing:
        await crud_notion_block_sync.update(
            db=db,
            object={"last_edited_time": block.last_edited_time, "content_fingerprint": fingerprint},
            id=existing["id"],
        )
    else:
        await crud_notion_block_sync.create(
            db=db,
            object=NotionBlockSyncCreateInternal(
                user_id=user_id,
                notion_block_id=block.id,
                notion_page_id=page_id,
                last_edited_time=block.last_edited_time,
                content_fingerprint=fingerprint,
            ),
        )
