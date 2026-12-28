"""Notion clarification tools (fold #6, plan §7). A block flagged `insufficient_context`
(engine #4) opens a dedicated clarification conversation; here the agent reads the real block +
its page and resolves the ambiguity by linking the block to a goal. Everything is scoped to the
user's OLDEST pending clarification block (`get_oldest_pending_clarification`), so the model never
has to carry a 32-char Notion id. This subsumes N-59: the agent reads the actual block instead of
being handed a bare id with no context.

Only the clarification conversation gets these tools (`CLARIFICATION_TOOLS`); normal chat does not.
"""

import uuid as uuid_pkg
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from ...crud.crud_notion_block_sync import crud_notion_block_sync
from ...crud.crud_notion_connection import crud_notion_connection
from ..crypto import decrypt_token
from ..goals.context import load_open_goals
from ..notion.clarification import get_oldest_pending_clarification
from ..notion.client import fetch_all_blocks_recursive, get_block
from ..notion.persistence import NotionPersistenceAction, persist_notion_block_outcome
from .agent import Tool, ToolActionFailed
from .agent_tools import _resolve_one
from .provider import ToolDefinition

NOTION_PAGE_TEXT_LIMIT = 4000


async def _notion_token(db: AsyncSession, user_id: uuid_pkg.UUID) -> str:
    connection = await crud_notion_connection.get(db=db, user_id=user_id, revoked_at=None)
    if not connection:
        raise ToolActionFailed("The user's Notion isn't connected, so I can't read the page.")
    return decrypt_token(connection["access_token"])


async def _pending(db: AsyncSession, user_id: uuid_pkg.UUID) -> dict[str, Any]:
    pending = await get_oldest_pending_clarification(db, user_id)
    if not pending:
        raise ToolActionFailed("There's no Notion block waiting for clarification right now.")
    return pending


def _deep_link(page_id: str, block_id: str) -> str:
    return f"https://www.notion.so/{page_id.replace('-', '')}#{block_id.replace('-', '')}"


async def _read_notion_clarification(db: AsyncSession, user_id: uuid_pkg.UUID, args: dict) -> str:
    pending = await _pending(db, user_id)
    token = await _notion_token(db, user_id)
    block = await get_block(token, pending["notion_block_id"])
    page_blocks = await fetch_all_blocks_recursive(token, pending["notion_page_id"])
    page_text = "\n".join(b.plain_text for b in page_blocks if b.plain_text)[:NOTION_PAGE_TEXT_LIMIT]
    return (
        f"The block in question:\n{block.plain_text or '(no text)'}\n\n"
        f"The rest of that Notion page:\n{page_text or '(empty)'}\n\n"
        f"Open it in Notion: {_deep_link(pending['notion_page_id'], pending['notion_block_id'])}"
    )


async def _link_notion_block_to_goal(db: AsyncSession, user_id: uuid_pkg.UUID, args: dict) -> str:
    query = (args.get("goal_query") or "").strip()
    if not query:
        raise ToolActionFailed("Which goal should it link to?")
    pending = await _pending(db, user_id)
    goal = _resolve_one(await load_open_goals(db, user_id), query, "open goal")
    await persist_notion_block_outcome(
        db,
        user_id,
        pending["notion_block_id"],
        pending["notion_page_id"],
        f"Notion block {pending['notion_block_id']} (clarified via chat)",
        [NotionPersistenceAction(kind="link", item_type="goal", item_id=goal["id"])],
    )
    await crud_notion_block_sync.update(db=db, object={"clarification_requested_at": None}, id=pending["id"])
    return f"Linked that Notion block to your goal “{goal['title']}”."


CLARIFICATION_TOOLS: list[Tool] = [
    Tool(
        definition=ToolDefinition(
            name="read_notion_clarification",
            description=(
                "Read the Notion block that is waiting for clarification, the rest of its page and a link to it. "
                "Use it before you ask or answer about that block. Not for any other Notion page. "
                "No parameters. Returns the text, or says nothing is waiting."
            ),
            parameters={"type": "object", "properties": {}},
        ),
        handler=_read_notion_clarification,
    ),
    Tool(
        definition=ToolDefinition(
            name="link_notion_block_to_goal",
            description=(
                "Settle the pending Notion clarification by linking that block to one of the user's open goals. "
                "Use it once the user has said which goal it belongs to; if the goal is new, call create_goal "
                "first. Not for linking tasks to goals. goal_query is part of the goal's title. Asks the user "
                "to confirm; returns what was linked."
            ),
            parameters={
                "type": "object",
                "properties": {"goal_query": {"type": "string"}},
                "required": ["goal_query"],
            },
        ),
        handler=_link_notion_block_to_goal,
        writes=True,
        always_allowed=True,
        confirm_label=lambda a: f"Link that Notion block to the goal matching “{a.get('goal_query', '')}”?",
    ),
]
