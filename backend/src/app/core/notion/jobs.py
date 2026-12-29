"""ARQ job functions for the Notion channel — registered on `core/worker.py`'s
`WorkerSettings`. Every job opens its own DB session via `local_session()`, same
convention as `core/integrations/jobs.py`/`core/telegram/jobs.py`. `_retry_delay_seconds`
is imported rather than redefined — matches `core/telegram/jobs.py`'s own precedent."""

import uuid as uuid_pkg
from datetime import UTC, datetime, timedelta
from typing import Any

from arq import Retry
from sqlalchemy import or_, select, true
from sqlalchemy.ext.asyncio import AsyncSession

from ...crud.crud_notion_connection import crud_notion_connection
from ...crud.crud_notion_shared_page import crud_notion_shared_page
from ...models.goal import Goal
from ...models.message import Message
from ...models.task import Task
from ...models.user import User
from ...schemas.notion_shared_page import NotionSharedPageCreateInternal
from ..config import settings
from ..crypto import decrypt_token
from ..db.database import local_session
from ..integrations.jobs import _retry_delay_seconds
from ..llm.service import BudgetExceededError
from ..logger import logging
from .audit import record_notion_classification_decision, record_notion_page_access
from .client import fetch_all_blocks_recursive, search_accessible_pages
from .edit_gate import masked_page_context, process_changed_block
from .initial_extraction import run_initial_extraction
from .resolution import resolve_user_for_page

logger = logging.getLogger(__name__)


async def _log_failed_block(db: AsyncSession, user_id: uuid_pkg.UUID, block_id: str) -> None:
    """A block that failed is retried by the next check; this records that it happened."""
    try:
        await record_notion_classification_decision(
            db, user_id, mode="anchored", block_id=block_id, outcome="failed", items_created=0
        )
    except Exception:
        logger.exception(f"Could not log the failed Notion block {block_id}.")
        await db.rollback()


async def run_notion_initial_extraction(ctx: dict[str, Any], page_id: str) -> None:
    async with local_session() as db:
        resolved = await resolve_user_for_page(db, page_id)
        if resolved is None:
            logger.warning(f"Could not resolve a user for Notion page {page_id}, skipping.")
            return
        user_id, access_token = resolved

        try:
            await run_initial_extraction(db, user_id, access_token, page_id)
        except BudgetExceededError:
            logger.info(f"Daily cap reached; Notion page {page_id} waits for a later check.")
        except Exception as exc:
            logger.exception(f"run_notion_initial_extraction failed for page {page_id}")
            raise Retry(defer=_retry_delay_seconds(ctx.get("job_try", 1))) from exc


async def process_notion_content_updated(ctx: dict[str, Any], page_id: str, updated_block_ids: list[str]) -> None:
    async with local_session() as db:
        resolved = await resolve_user_for_page(db, page_id)
        if resolved is None:
            logger.warning(f"Could not resolve a user for Notion page {page_id}, skipping.")
            return
        user_id, access_token = resolved

        try:
            full_page_blocks = await fetch_all_blocks_recursive(access_token, page_id)
        except Exception as exc:
            logger.exception(f"Failed to fetch blocks for Notion page {page_id}")
            raise Retry(defer=_retry_delay_seconds(ctx.get("job_try", 1))) from exc
        await record_notion_page_access(db, user_id, page_id)  # one access-audit row per page read (§5.3)

        # Mask, render + summarize the page ONCE per event (N-52, 1.10.10), reused across every block.
        redis = ctx["redis"]
        try:
            redactor, page_context = await masked_page_context(db, user_id, full_page_blocks)
            for block_id in updated_block_ids:
                try:
                    await process_changed_block(
                        db, redis, user_id, page_id, block_id, full_page_blocks, page_context, redactor
                    )
                except BudgetExceededError:
                    raise
                except Exception:
                    logger.exception(f"Failed to process changed Notion block {block_id} on page {page_id}")
                    await db.rollback()
                    await _log_failed_block(db, user_id, block_id)
        except BudgetExceededError:
            logger.info(f"Daily cap reached; the rest of Notion page {page_id} waits for a later check.")


async def _active_notion_user_ids(db: Any, window_days: int) -> set[uuid_pkg.UUID]:
    """A user counts as active if they have a `Message`, `Task`, or `Goal`
    with a recent `created_at`/`updated_at` within `window_days` — a new, explicitly-
    stated definition (no existing "last active" concept in this codebase to reuse).
    Deliberately generous (any of three tables): under-counting here means a real edit
    goes un-reconciled up to `window_days` late. This is the gate for the daily cron only,
    which covers users with the briefing off; briefing users are re-checked just before each
    briefing, with no gate (decisions-log.md 2026-10-07).

    Deliberately does NOT filter out soft-deleted tasks or goals: deleting one is itself
    user activity, and FastCRUD's soft delete bumps `updated_at` (decisions-log.md 2026-09-24)."""
    threshold = datetime.now(UTC) - timedelta(days=window_days)

    conversation_ids = select(Message.user_id).where(Message.created_at >= threshold)
    task_ids = select(Task.user_id).where(or_(Task.created_at >= threshold, Task.updated_at >= threshold))
    goal_ids = select(Goal.user_id).where(or_(Goal.created_at >= threshold, Goal.updated_at >= threshold))

    active: set[uuid_pkg.UUID] = set()
    for stmt in (conversation_ids, task_ids, goal_ids):
        result = await db.execute(stmt)
        active.update(result.scalars().all())
    return active


async def _briefing_user_ids(db: Any) -> set[uuid_pkg.UUID]:
    result = await db.execute(select(User.id).where(User.briefing_enabled.is_(true())))
    return set(result.scalars().all())


async def reconcile_notion_pages(ctx: dict[str, Any]) -> None:
    """Cron, daily — the safety net for users with the briefing OFF. Users with the briefing on
    are skipped: their Notion is re-checked just before each briefing instead
    (`reconcile_notion_for_user`, the PRD's just-in-time trigger; decisions-log.md
    2026-10-07). Gated by the 30-day (default) active-user window so a dormant tenant costs
    nothing."""
    redis = ctx["redis"]
    async with local_session() as db:
        active_user_ids = await _active_notion_user_ids(db, settings.NOTION_RECONCILIATION_ACTIVE_WINDOW_DAYS)
        if not active_user_ids:
            return
        briefing_user_ids = await _briefing_user_ids(db)

        connections_result = await crud_notion_connection.get_multi(db=db, revoked_at=None)
        for connection in connections_result["data"]:  # type: ignore[union-attr]
            if connection["user_id"] not in active_user_ids or connection["user_id"] in briefing_user_ids:
                continue
            try:
                await reconcile_notion_connection(db, redis, connection)
            except Exception:
                logger.exception(f"Notion reconciliation failed for connection {connection['id']}")
                await db.rollback()
                continue


async def reconcile_notion_for_user(db: Any, redis: Any, user_id: uuid_pkg.UUID) -> bool:
    """The just-in-time re-check before a user's briefing. False when the user has no active
    Notion connection. Errors are the caller's to handle (the briefing logs them and goes on
    with the data it has)."""
    connection = await crud_notion_connection.get(db=db, user_id=user_id, revoked_at=None)
    if not connection:
        return False
    await reconcile_notion_connection(db, redis, connection)
    return True


async def reconcile_notion_connection(db: Any, redis: Any, connection: dict[str, Any]) -> None:
    """One user's full re-check, shared by the daily cron and the pre-briefing re-check.
    Per-page and per-block failures are logged and skipped here."""
    access_token = decrypt_token(connection["access_token"])
    user_id = connection["user_id"]

    live_pages = await search_accessible_pages(access_token)
    live_page_ids = {page["id"] for page in live_pages}

    tracked_result = await crud_notion_shared_page.get_multi(db=db, user_id=user_id, revoked_at=None)
    tracked_pages: list[dict[str, Any]] = tracked_result["data"]  # type: ignore[assignment]
    for tracked in tracked_pages:
        if tracked["notion_page_id"] not in live_page_ids:
            # This is the ONLY place page-unshare is ever detected — Notion sends no
            # webhook for it.
            await crud_notion_shared_page.update(db=db, object={"revoked_at": datetime.now(UTC)}, id=tracked["id"])

    tracked_page_ids = {tracked["notion_page_id"] for tracked in tracked_pages}
    await sync_shared_pages(db, user_id, live_page_ids - tracked_page_ids)

    try:
        for page_id in live_page_ids:
            try:
                full_page_blocks = await fetch_all_blocks_recursive(access_token, page_id)
            except Exception:
                logger.exception(f"Reconciliation: failed to fetch blocks for page {page_id}")
                continue
            await record_notion_page_access(db, user_id, page_id)  # one access-audit row per page read (§5.3)

            try:
                redactor, page_context = await masked_page_context(db, user_id, full_page_blocks)
                for block in full_page_blocks:
                    try:
                        await process_changed_block(
                            db, redis, user_id, page_id, block.id, full_page_blocks, page_context, redactor
                        )
                    except BudgetExceededError:
                        raise
                    except Exception:
                        logger.exception(f"Reconciliation: failed to process block {block.id} on page {page_id}")
                        await db.rollback()
                        await _log_failed_block(db, user_id, block.id)
            except BudgetExceededError:
                raise
            except Exception:
                logger.exception(f"Reconciliation: failed to process page {page_id}")
                await db.rollback()
    except BudgetExceededError:
        # Unmarked blocks are picked up by the next daily or pre-briefing check.
        logger.info(f"Daily cap reached; Notion check for user {user_id} stops here.")


async def sync_shared_pages(db: Any, user_id: uuid_pkg.UUID, page_ids: set[str]) -> None:
    """Tracks each page Notion now lists: a page revoked earlier is un-revoked, not inserted again."""
    granted_at = datetime.now(UTC)
    for page_id in page_ids:
        existing = await crud_notion_shared_page.get(db=db, user_id=user_id, notion_page_id=page_id)
        if not existing:
            await crud_notion_shared_page.create(
                db=db,
                object=NotionSharedPageCreateInternal(user_id=user_id, notion_page_id=page_id, granted_at=granted_at),
            )
        elif existing["revoked_at"] is not None:
            await crud_notion_shared_page.update(
                db=db, object={"revoked_at": None, "granted_at": granted_at}, id=existing["id"]
            )
