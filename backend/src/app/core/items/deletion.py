"""Soft delete and restore of tasks and goals, shared by the REST routes and the chat agent (1.19).
Notion is never written to; a deleted item's `notion_block_link` row is kept."""

import uuid as uuid_pkg
from typing import Any

from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession

from ...crud.crud_goals import crud_goals
from ...crud.crud_tasks import crud_tasks
from ...models.task import Task


async def delete_item(db: AsyncSession, item_type: str, item_id: uuid_pkg.UUID) -> None:
    if item_type == "goal":
        # Soft delete doesn't fire the FK's ON DELETE SET NULL, so tasks linked to this goal are
        # un-linked here. Plain SQLAlchemy: FastCRUD's update raises when 0 rows match. Committed
        # together with the soft delete below (same session).
        await db.execute(update(Task).where(Task.goal_id == item_id).values(goal_id=None))
        await crud_goals.delete(db=db, id=item_id)
    else:
        await crud_tasks.delete(db=db, id=item_id)


async def undelete_item(db: AsyncSession, item_type: str, item_id: uuid_pkg.UUID) -> None:
    crud: Any = crud_goals if item_type == "goal" else crud_tasks
    await crud.update(db=db, object={"is_deleted": False, "deleted_at": None}, id=item_id)
