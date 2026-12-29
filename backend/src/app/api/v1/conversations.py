"""In-app conversation surface (Feature Fb): the sidebar list, starting + renaming a thread, and
posting a user turn. Posting persists the user message, publishes it to the live stream, and enqueues
`run_chat_reply` — the assistant turn arrives over SSE (`api/v1/stream.py`), never in the POST
response (PRD §5.1.4). Per-conversation history reuses `GET /feed?conversation_id=…`, not a route
here (one cursor/ETag path)."""

import uuid as uuid_pkg
from datetime import UTC, datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Request, Response
from fastcrud import PaginatedListResponse, compute_offset, paginated_response
from sqlalchemy.ext.asyncio import AsyncSession

from ...core.chat.deletion import delete_conversations
from ...core.chat.routing import on_user_sent
from ...core.config import settings
from ...core.db.database import async_get_db
from ...core.exceptions.http_exceptions import BadRequestException, ForbiddenException, NotFoundException
from ...core.memory.extraction_jobs import extraction_job_id
from ...core.realtime.stream import publish_message
from ...core.utils import cache, queue
from ...core.utils.etag import with_etag
from ...crud.crud_conversations import crud_conversations
from ...crud.crud_messages import crud_messages
from ...schemas.conversation import ConversationCreate, ConversationCreateInternal, ConversationRead, ConversationUpdate
from ...schemas.message import ChatMessageCreate, MessageCreateInternal, MessageRead
from ..dependencies import get_current_user

router = APIRouter(prefix="/conversations", tags=["conversations"])

# The placeholder a user_started thread opens with; the first posted message replaces it (N-54).
NEW_CONVERSATION_TITLE = "New chat"


def _title_from_message(content: str) -> str:
    """Auto-title from the first message: its first non-empty line, trimmed to the column (title is
    `String(200)`); long lines are cut to 80 chars with an ellipsis."""
    first_line = next((line.strip() for line in content.splitlines() if line.strip()), content.strip())
    return first_line if len(first_line) <= 80 else first_line[:79].rstrip() + "…"


async def _get_owned_conversation(
    db: AsyncSession, conversation_id: uuid_pkg.UUID, current_user: dict
) -> dict[str, Any]:
    conversation = await crud_conversations.get(db=db, id=conversation_id, schema_to_select=ConversationRead)
    if not conversation:
        raise NotFoundException("Conversation not found.")
    if conversation["user_id"] != current_user["id"]:
        raise ForbiddenException("You do not have access to this conversation.")
    return conversation  # type: ignore[return-value]


@router.get("", response_model=PaginatedListResponse[ConversationRead], status_code=200)
async def read_conversations(
    request: Request,
    response: Response,
    current_user: Annotated[dict, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(async_get_db)],
    page: Annotated[int, Query(ge=1)] = 1,
    items_per_page: Annotated[int, Query(ge=1, le=100)] = 20,
) -> dict | Response:
    """The sidebar list, most-recently-active first (the `ix_conversation_user_id_last_activity_at`
    index walk). Answers `304` when the browser's cached copy is still current (core/utils/etag.py)."""
    crud_data = await crud_conversations.get_multi(
        db=db,
        offset=compute_offset(page, items_per_page),
        limit=items_per_page,
        schema_to_select=ConversationRead,
        sort_columns=["last_activity_at", "id"],
        sort_orders=["desc", "desc"],
        user_id=current_user["id"],
    )
    payload = paginated_response(crud_data=crud_data, page=page, items_per_page=items_per_page)
    return with_etag(request, response, payload, current_user["id"])


@router.post("", response_model=ConversationRead, status_code=201)
async def write_conversation(
    body: ConversationCreate,
    current_user: Annotated[dict, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(async_get_db)],
) -> dict[str, Any]:
    """Start a blank `user_started` thread. No message yet — the first `POST …/messages` auto-titles
    it if the caller left the title blank (N-54)."""
    created: dict[str, Any] = await crud_conversations.create(
        db=db,
        object=ConversationCreateInternal(
            user_id=current_user["id"], kind="user_started", title=(body.title or NEW_CONVERSATION_TITLE)
        ),
        schema_to_select=ConversationRead,
    )
    return created


@router.patch("/{conversation_id}", response_model=ConversationRead, status_code=200)
async def patch_conversation(
    conversation_id: uuid_pkg.UUID,
    body: ConversationUpdate,
    current_user: Annotated[dict, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(async_get_db)],
) -> dict[str, Any] | ConversationRead | None:
    """Rename a conversation (N-54). Owner-checked."""
    await _get_owned_conversation(db, conversation_id, current_user)
    if body.title is None:
        raise BadRequestException("A title is required.")
    updated = await crud_conversations.update(
        db=db, object={"title": body.title}, id=conversation_id, schema_to_select=ConversationRead, return_as_model=True
    )
    return updated


@router.delete("/{conversation_id}", status_code=204)
async def erase_conversation(
    conversation_id: uuid_pkg.UUID,
    current_user: Annotated[dict, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(async_get_db)],
) -> None:
    """Permanently delete one chat (issue 23). Owner-checked."""
    await _get_owned_conversation(db, conversation_id, current_user)
    await delete_conversations(db, current_user["id"], conversation_id)


@router.post("/{conversation_id}/messages", response_model=MessageRead, status_code=201)
async def write_conversation_message(
    conversation_id: uuid_pkg.UUID,
    body: ChatMessageCreate,
    current_user: Annotated[dict, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(async_get_db)],
) -> dict[str, Any]:
    """Persist the user turn, bump the conversation's recency, auto-title it if still untitled, publish
    the turn to the live stream, and enqueue `run_chat_reply`. Returns the stored user message; the
    assistant reply arrives over SSE."""
    conversation = await _get_owned_conversation(db, conversation_id, current_user)

    message: dict[str, Any] = await crud_messages.create(
        db=db,
        object=MessageCreateInternal(
            user_id=current_user["id"],
            conversation_id=conversation_id,
            role="user",
            type="text",
            channel="in_app",
            content=body.content,
        ),
        schema_to_select=MessageRead,
        commit=False,
    )
    now = datetime.now(UTC)
    await on_user_sent(db, conversation_id, now)  # bump recency (no Telegram head for an in-app turn)
    if conversation["kind"] == "user_started" and conversation["title"] == NEW_CONVERSATION_TITLE:
        await crud_conversations.update(
            db=db, object={"title": _title_from_message(body.content)}, id=conversation_id, commit=False
        )
    await db.commit()

    if cache.client is not None:
        await publish_message(cache.client, current_user["id"], message)
    await queue.pool.enqueue_job("run_chat_reply", str(current_user["id"]), str(conversation_id))  # type: ignore[union-attr]
    # (Re)arm the idle timer for memory extraction, as the Telegram path does.
    if conversation["kind"] != "clarification":
        await queue.pool.enqueue_job(  # type: ignore[union-attr]
            "run_conversation_extraction",
            str(conversation_id),
            _job_id=extraction_job_id(conversation_id),
            _defer_by=settings.CHAT_EXTRACTION_IDLE_SECONDS,
        )
    return message
