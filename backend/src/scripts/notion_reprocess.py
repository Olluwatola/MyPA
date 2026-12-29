"""Process again the Notion blocks that were watermarked but never turned into anything (1.19: they
failed while the watermark was saved first). Share the pages with the integration again in Notion
first. Calls the real model, within the daily cap.

    uv run python -m src.scripts.notion_reprocess            # shows the count, asks, then reprocesses
    uv run python -m src.scripts.notion_reprocess --restore  # undo: put the saved watermarks back

The saved file holds block and page ids, no text.
"""

import argparse
import asyncio
import json
from datetime import datetime
from pathlib import Path
from uuid import UUID

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from ..app.core.db.database import local_session
from ..app.core.llm.embedding_model import init_embedding_model
from ..app.core.notion.jobs import reconcile_notion_for_user
from ..app.core.setup import (
    build_llm_service,
    close_redis_cache_pool,
    close_redis_queue_pool,
    create_redis_cache_pool,
    create_redis_queue_pool,
)
from ..app.core.utils import queue
from ..app.models.notion_block_link import NotionBlockLink
from ..app.models.notion_block_sync import NotionBlockSync as Sync

SAVE_PATH = Path("notion_watermarks.json")
FIELDS = ("user_id", "notion_block_id", "notion_page_id", "last_edited_time", "content_fingerprint")


async def reprocess(db: AsyncSession) -> None:
    # A block waiting on a clarification keeps its watermark, or the question would be lost.
    rows = list(
        await db.scalars(
            select(Sync).where(
                Sync.clarification_requested_at.is_(None),
                ~select(NotionBlockLink.id)
                .where(
                    NotionBlockLink.user_id == Sync.user_id, NotionBlockLink.notion_block_id == Sync.notion_block_id
                )
                .exists(),
            )
        )
    )
    if not rows:
        print("Nothing to reprocess.")
        return
    if input(f"Reprocess {len(rows)} blocks? [y/N] ").strip().lower() != "y":
        return
    if SAVE_PATH.exists():
        print(f"{SAVE_PATH} already exists; move it first so it isn't overwritten.")
        return
    SAVE_PATH.write_text(json.dumps([{f: str(getattr(row, f)) for f in FIELDS} for row in rows]), encoding="utf-8")
    user_ids = {row.user_id for row in rows}
    await db.execute(delete(Sync).where(Sync.id.in_([row.id for row in rows])))
    await db.commit()
    for user_id in user_ids:
        if not await reconcile_notion_for_user(db, queue.pool, user_id):
            print(f"User {user_id} has no active Notion connection.")
    print(f"Done. Undo with --restore ({SAVE_PATH}).")


async def restore(db: AsyncSession) -> None:
    """Puts back the saved watermarks for blocks that have none now."""
    saved = json.loads(SAVE_PATH.read_text(encoding="utf-8"))
    present = set((await db.execute(select(Sync.user_id, Sync.notion_block_id))).all())
    added = 0
    for row in saved:
        user_id = UUID(row["user_id"])
        if (user_id, row["notion_block_id"]) in present:
            continue
        db.add(
            Sync(
                user_id=user_id,
                notion_block_id=row["notion_block_id"],
                notion_page_id=row["notion_page_id"],
                last_edited_time=datetime.fromisoformat(row["last_edited_time"]),
                content_fingerprint=int(row["content_fingerprint"]),
            )
        )
        added += 1
    await db.commit()
    print(f"Restored {added} watermarks.")


async def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--restore", action="store_true", help=f"put back the watermarks saved in {SAVE_PATH}")
    args = parser.parse_args()
    async with local_session() as db:
        if args.restore:
            await restore(db)
            return
        build_llm_service()
        await init_embedding_model()
        await create_redis_queue_pool()
        await create_redis_cache_pool()
        try:
            await reprocess(db)
        finally:
            await close_redis_queue_pool()
            await close_redis_cache_pool()


if __name__ == "__main__":
    asyncio.run(main())
