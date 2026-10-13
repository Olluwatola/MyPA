"""The in-app feed (Feature 1.10; open item B-04 parts 2 and 4): paginated history and
answering a message. The briefing is the only answerable type in 1.10; Feature 1.11's
interrupts reuse the same response route.

No POST-a-message route and no SSE stream yet (rest of B-04). Until the stream exists, an
answer's follow-up shows up in `GET /feed` a few seconds after the pick (it's made by a
background job), so the chat screen refetches.
"""

import uuid as uuid_pkg
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Request, Response
from sqlalchemy.ext.asyncio import AsyncSession

from ...core.briefing.picks import record_briefing_pick
from ...core.db.database import async_get_db
from ...core.exceptions.http_exceptions import BadRequestException, ForbiddenException, NotFoundException
from ...core.utils import queue
from ...core.utils.etag import with_etag
from ...crud.crud_feed_messages import crud_feed_messages
from ...schemas.feed_message import FeedMessageRead, FeedPageRead, FeedResponseCreate, FeedResponseRead
from ..dependencies import get_current_user

router = APIRouter(prefix="/feed", tags=["feed"])

PICK_ERRORS = {
    "invalid_option": "That option isn't on this briefing.",
    "not_today": "That briefing is from an earlier day.",
}


async def _get_owned_message(db: AsyncSession, message_id: uuid_pkg.UUID, current_user: dict) -> dict[str, Any]:
    message = await crud_feed_messages.get(db=db, id=message_id)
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
) -> dict | Response:
    """Newest first, `limit` per page; pass the response's `next_before` as `before` for the next
    (older) page. `next_before` is set whenever a page came back full, so the last page can be
    empty (FastCRUD's cursor rule). The order key is `seq`, which the SSE stream will also use
    as its event id. Answers `304` when the browser's copy is current (core/utils/etag.py)."""
    page = await crud_feed_messages.get_multi_by_cursor(
        db=db,
        cursor=before,
        limit=limit,
        schema_to_select=FeedMessageRead,
        sort_column="seq",
        sort_order="desc",
        user_id=current_user["id"],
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
    Only today's briefing can be answered."""
    message = await _get_owned_message(db, message_id, current_user)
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

    current = await crud_feed_messages.get(db=db, id=message_id, schema_to_select=FeedMessageRead)
    return {"accepted": outcome == "accepted", "message": current}
