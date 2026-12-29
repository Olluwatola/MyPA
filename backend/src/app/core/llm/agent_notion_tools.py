"""Notion clarification tools (fold #6, 1.23). A `clarification` chat lists unclear blocks by number; here
the agent reads them with their pages and settles each one: link it to a goal, make it a task, or skip it.
Only the blocks of the chat being answered are visible, so the model never carries a Notion id.

Only clarification chats get these tools (`CLARIFICATION_TOOLS`), on the first run and on resume.
"""

import uuid as uuid_pkg
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from ...crud.crud_conversations import crud_conversations
from ...crud.crud_notion_block_sync import crud_notion_block_sync
from ...crud.crud_notion_connection import crud_notion_connection
from ...schemas.conversation import ConversationRead
from ..crypto import decrypt_token
from ..goals.context import load_open_goals
from ..notion.clarification import pending_blocks
from ..notion.client import fetch_all_blocks_recursive, get_block
from ..notion.persistence import NotionPersistenceAction, persist_notion_block_outcome
from .agent import Tool, ToolActionFailed
from .agent_calendar_tools import log_reads
from .agent_tools import AGENT_TOOLS, _resolve_one, current_turn_origin
from .provider import ToolDefinition

NOTION_PAGE_TEXT_LIMIT = 4000


async def _notion_token(db: AsyncSession, user_id: uuid_pkg.UUID) -> str:
    connection = await crud_notion_connection.get(db=db, user_id=user_id, revoked_at=None)
    if not connection:
        raise ToolActionFailed("The user's Notion isn't connected, so I can't read the page.")
    return decrypt_token(connection["access_token"])


async def _pending(db: AsyncSession, user_id: uuid_pkg.UUID) -> list[dict[str, Any]]:
    origin = current_turn_origin.get()  # names the chat being answered
    blocks = await pending_blocks(db, user_id, uuid_pkg.UUID(origin.ref)) if origin and origin.ref else []
    if not blocks:
        raise ToolActionFailed("There's no Notion line in this chat waiting for an answer.")
    return blocks


def _deep_link(page_id: str, block_id: str) -> str:
    return f"https://www.notion.so/{page_id.replace('-', '')}#{block_id.replace('-', '')}"


async def _read_notion_clarification(db: AsyncSession, user_id: uuid_pkg.UUID, args: dict) -> str:
    pending = await _pending(db, user_id)
    token = await _notion_token(db, user_id)
    await log_reads(db, user_id, "notion", [p["notion_block_id"] for p in pending], "notion_clarification")
    page_ids = list(dict.fromkeys(p["notion_page_id"] for p in pending))
    pages = {page_id: await fetch_all_blocks_recursive(token, page_id) for page_id in page_ids}
    parts = []
    for p in pending:
        text = next((b.plain_text for b in pages[p["notion_page_id"]] if b.id == p["notion_block_id"]), "")
        link = _deep_link(p["notion_page_id"], p["notion_block_id"])
        parts.append(f"Line {p['number']}: {text or '(no text)'}\n{link}")
    for blocks in pages.values():
        page_text = "\n".join(b.plain_text for b in blocks if b.plain_text)
        parts.append(f"Its page:\n{page_text[: NOTION_PAGE_TEXT_LIMIT // len(pages)] or '(empty)'}")
    return "\n\n".join(parts)


async def _settle_notion_block(db: AsyncSession, user_id: uuid_pkg.UUID, args: dict) -> str:
    action = args.get("action")
    if action not in ("goal", "task", "skip"):
        raise ToolActionFailed("action must be goal, task or skip.")
    query = (args.get("goal_query") or "").strip()
    if action == "goal" and not query:
        raise ToolActionFailed("Which goal should it link to?")
    pending = await _pending(db, user_id)
    number = args.get("number")
    block = next((p for p in pending if str(p["number"]) == str(number)), None)
    if block is None:
        raise ToolActionFailed(f"Line {number} is already settled or isn't in this list.")

    done = f"Skipped line {number}."
    if action != "skip":
        if action == "goal":
            goal = _resolve_one(await load_open_goals(db, user_id), query, "open goal")
            outcome = NotionPersistenceAction(kind="link", item_type="goal", item_id=goal["id"])
            done = f"Linked line {number} to your goal “{goal['title']}”."
        else:
            token = await _notion_token(db, user_id)
            text = (await get_block(token, block["notion_block_id"])).plain_text.strip()[:255]
            if not text:
                raise ToolActionFailed(f"Line {number} is empty in Notion now; skip it instead.")
            await log_reads(db, user_id, "notion", [block["notion_block_id"]], "notion_clarification")
            outcome = NotionPersistenceAction(kind="create", item_type="task", title=text, confidence=1.0)
            done = f"Made line {number} a task: “{text}”."
        await persist_notion_block_outcome(
            db,
            user_id,
            block["notion_block_id"],
            block["notion_page_id"],
            f"Notion block {block['notion_block_id']} (clarified via chat)",
            [outcome],
        )
    await crud_notion_block_sync.update(db=db, object={"clarification_requested_at": None}, id=block["id"])
    return done


def _settle_label(args: dict) -> str:
    number = args.get("number", "?")
    if args.get("action") == "goal":
        return f"File line {number} under the goal matching “{args.get('goal_query', '')}”?"
    if args.get("action") == "task":
        return f"Make line {number} a new task?"
    return f"Skip line {number}?"


CLARIFICATION_TOOLS: list[Tool] = [
    Tool(
        definition=ToolDefinition(
            name="read_notion_clarification",
            description=(
                "Read the numbered Notion lines of this chat that still wait for an answer, with their pages and "
                "links. Use it before you ask or answer about them. Not for any other Notion page. "
                "No parameters. Returns the text, or says nothing is waiting."
            ),
            parameters={"type": "object", "properties": {}},
        ),
        handler=_read_notion_clarification,
    ),
    Tool(
        definition=ToolDefinition(
            name="settle_notion_block",
            description=(
                "Settle one numbered line of this chat's Notion list, once the user has answered for that line. "
                "action goal links it to an open goal (goal_query is part of its title; if the goal is new, call "
                "create_goal first); action task creates a task from the line (don't also call create_task); "
                "action skip stops asking about it. Not for tasks or goals outside the list. Asks the user to "
                "confirm; returns what was done."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "number": {"type": "integer"},
                    "action": {"type": "string", "enum": ["goal", "task", "skip"]},
                    "goal_query": {"type": "string"},
                },
                "required": ["number", "action"],
            },
        ),
        handler=_settle_notion_block,
        writes=True,
        always_allowed=True,
        confirm_label=_settle_label,
    ),
]


async def tools_for_chat(db: AsyncSession, user_id: uuid_pkg.UUID, conversation_id: uuid_pkg.UUID) -> list[Tool]:
    """What a resumed run may call: a Notion list's chat keeps its own tools."""
    chat = await crud_conversations.get(
        db=db, id=conversation_id, user_id=user_id, schema_to_select=ConversationRead
    )
    return AGENT_TOOLS + CLARIFICATION_TOOLS if chat and chat["kind"] == "clarification" else AGENT_TOOLS
