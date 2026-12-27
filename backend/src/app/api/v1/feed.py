"""The in-app feed (Feature 1.10; open item B-04 parts 2 and 4): paginated history and
answering a message. The briefing is the only answerable type in 1.10; Feature 1.11's
interrupts reuse the same response route.

`GET /feed` takes an optional `conversation_id` to scope the page to one thread (the per-conversation
history F1.2 reads). Posting a new message and the live SSE stream live in `conversations.py` /
`stream.py` (Feature Fb); an answer's background follow-up now arrives over that stream, and a client
that missed it still picks it up on the stream's `Last-Event-ID` replay or a `GET /feed` refetch.
"""

import uuid as uuid_pkg
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Request, Response
from sqlalchemy.ext.asyncio import AsyncSession

from ...core.briefing.picks import record_briefing_pick
from ...core.db.database import async_get_db
from ...core.exceptions.http_exceptions import BadRequestException, ForbiddenException, NotFoundException
from ...core.feed.resolution import resolve_message
from ...core.llm.approvals import answer_confirmation
from ...core.utils import queue
from ...core.utils.etag import with_etag
from ...crud.crud_messages import crud_messages
from ...schemas.message import FeedPageRead, FeedResponseCreate, FeedResponseRead, MessageRead
from ..dependencies import get_current_user

router = APIRouter(prefix="/feed", tags=["feed"])

PICK_ERRORS = {
    "invalid_option": "That option isn't on this briefing.",
    "not_today": "That briefing is from an earlier day.",
}


async def _get_owned_message(db: AsyncSession, message_id: uuid_pkg.UUID, current_user: dict) -> dict[str, Any]:
    message = await crud_messages.get(db=db, id=message_id)
    if not message:
        raise NotFoundException("Message not found.")
    if message["user_id"] != current_user["id"]:
        raise ForbiddenException("You do not have access to this message.")
    return message


@router.get("", response_model=FeedPageRead, status_code=200)
async def read_feed(
    request: Request,
    response: Response,
    current_user: Annotated[dict, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(async_get_db)],
    before: Annotated[int | None, Query(ge=1)] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 30,
    conversation_id: uuid_pkg.UUID | None = None,
) -> dict | Response:
    """Newest first, `limit` per page; pass the response's `next_before` as `before` for the next
    (older) page. `next_before` is set whenever a page came back full, so the last page can be
    empty (FastCRUD's cursor rule). The order key is `seq`, which the SSE stream also uses as its
    event id. `conversation_id` scopes the page to one thread (the per-conversation history F1.2
    reads); omitted, it's the flat cross-conversation feed. The `user_id` filter already tenant-scopes
    the rows, so an id that isn't the caller's simply returns an empty page. Answers `304` when the
    browser's copy is current (core/utils/etag.py)."""
    # conversation_id is added only when set — passing it as None would filter on IS NULL.
    extra: dict[str, Any] = {"conversation_id": conversation_id} if conversation_id is not None else {}
    page = await crud_messages.get_multi_by_cursor(  # type: ignore[call-overload]
        db=db,
        cursor=before,
        limit=limit,
        schema_to_select=MessageRead,
        sort_column="seq",
        sort_order="desc",
        user_id=current_user["id"],
        **extra,
    )
    payload = {"data": page["data"], "next_before": page["next_cursor"]}
    return with_etag(request, response, payload, current_user["id"])


@router.post("/{message_id}/response", response_model=FeedResponseRead, status_code=200)
async def write_feed_response(
    message_id: uuid_pkg.UUID,
    body: FeedResponseCreate,
    current_user: Annotated[dict, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(async_get_db)],
) -> dict[str, Any]:
    """Answer a message with one of its option ids or free text. A message already answered
    gives `accepted: false` with the earlier answer unchanged (a double click isn't an error).
    Answerable types: today's briefing, and a 1.11 `interrupt` (single or multi-select)."""
    message = await _get_owned_message(db, message_id, current_user)
    if message["type"] == "interrupt":
        return await _answer_interrupt(db, current_user, message, body)
    if message["type"] == "task_confirmation":
        return await _answer_confirmation(db, current_user, message, body)
    if message["type"] != "briefing":
        raise BadRequestException("This message can't be answered.")

    outcome = await record_briefing_pick(
        db,
        current_user,
        message,
        option_id=body.option_id,
        text=body.text,
        channel="in_app",
        follow_up_queue=queue.pool,
    )
    if outcome in PICK_ERRORS:
        raise BadRequestException(PICK_ERRORS[outcome])

    current = await crud_messages.get(db=db, id=message_id, schema_to_select=MessageRead)
    return {"accepted": outcome == "accepted", "message": current}


async def _answer_confirmation(
    db: AsyncSession, current_user: dict, message: dict[str, Any], body: FeedResponseCreate
) -> dict[str, Any]:
    """Approve or refuse a paused write with its buttons; typed text is never an approval."""
    if body.text is not None or message["agent_run_id"] is None:
        raise BadRequestException("Use the buttons to answer this.")
    multiselect = bool((message["payload"] or {}).get("multiselect"))
    if multiselect != (body.option_ids is not None):
        raise BadRequestException("That doesn't answer this question.")

    outcome: str = "already_answered"
    if message["resolved_at"] is None:
        outcome = await answer_confirmation(
            db,
            current_user["id"],
            message["agent_run_id"],
            option_id=body.option_id,
            option_ids=body.option_ids,
            channel="in_app",
            queue=queue.pool,
        )
    if outcome == "invalid":
        raise BadRequestException("That option isn't on this question.")

    current = await crud_messages.get(db=db, id=message["id"], schema_to_select=MessageRead)
    return {"accepted": outcome == "accepted", "message": current}


async def _answer_interrupt(
    db: AsyncSession, current_user: dict, message: dict[str, Any], body: FeedResponseCreate
) -> dict[str, Any]:
    """Answer a 1.11 interrupt: validate the picks against the message's own options, record the
    answer, and enqueue the agent-run resume. The answer is in-app, so the resume delivers over SSE
    (Feature Fb) — `resume_agent_ask` with `chat_id=None` — and the resumed reply is published to the
    user's live stream; no Telegram link is required."""
    multiselect = bool((message["payload"] or {}).get("multiselect"))
    if multiselect and body.option_id is not None:
        raise BadRequestException("This question takes several answers — use option_ids.")
    if not multiselect and body.option_ids is not None:
        raise BadRequestException("This question takes a single answer.")

    submitted = (body.option_ids or []) if multiselect else ([body.option_id] if body.option_id else [])
    valid_ids = {o["id"] for o in (message["options"] or [])}
    if any(oid not in valid_ids for oid in submitted):
        raise BadRequestException("That option isn't on this question.")

    accepted = await resolve_message(
        db,
        message["id"],
        current_user["id"],
        option_id=(body.option_id if not multiselect else None),
        option_ids=(body.option_ids if multiselect else None),
        text=body.text,
        channel="in_app",
    )
    if accepted and message["agent_run_id"] is not None and queue.pool is not None:
        # The answer came in-app, so the resume delivers over SSE (chat_id=None) — no Telegram link
        # required (Feature Fb). The resumed reply is published to the user's live stream.
        await queue.pool.enqueue_job(
            "resume_agent_ask",
            str(current_user["id"]),
            None,
            str(message["agent_run_id"]),
            submitted or None,
            body.text,
        )

    current = await crud_messages.get(db=db, id=message["id"], schema_to_select=MessageRead)
    return {"accepted": accepted, "message": current}
