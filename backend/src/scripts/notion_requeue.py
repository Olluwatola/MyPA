"""One-off (1.23): put the Notion blocks already asked about one by one back in the queue, so they come back
as daily lists. Deletes their question chats, replies included.

    uv run python -m src.scripts.notion_requeue    # shows the count and asks first
"""

import asyncio
from datetime import timedelta

from sqlalchemy import select, update

from ..app.core.chat.deletion import delete_conversations
from ..app.core.db.database import local_session
from ..app.models.conversation import Conversation
from ..app.models.notion_block_sync import NotionBlockSync as Sync


async def main() -> None:
    async with local_session() as db:
        rows = (
            await db.execute(
                select(Sync.id, Sync.user_id, Sync.clarification_requested_at).where(
                    Sync.clarification_requested_at.is_not(None)
                )
            )
        ).all()
        chats = set()
        for row in rows:
            asked = row.clarification_requested_at
            found = await db.execute(
                select(Conversation.id, Conversation.user_id).where(
                    Conversation.user_id == row.user_id,
                    Conversation.kind == "clarification",
                    Conversation.created_at.between(asked - timedelta(seconds=5), asked + timedelta(seconds=5)),
                )
            )
            chats.update(found.all())
        if not rows:
            print("Nothing is waiting.")
            return
        if input(f"Delete {len(chats)} question chats and queue {len(rows)} blocks again? [y/N] ").lower() != "y":
            return
        # Queued first: if a delete fails, no block is forgotten.
        await db.execute(update(Sync).where(Sync.id.in_([r.id for r in rows])).values(clarification_summary="a block"))
        await db.commit()
        for chat in chats:
            await delete_conversations(db, chat.user_id, chat.id)
        await db.execute(update(Sync).where(Sync.id.in_([r.id for r in rows])).values(clarification_requested_at=None))
        await db.commit()
        print("Done. The next list goes out within the hour.")


if __name__ == "__main__":
    asyncio.run(main())
