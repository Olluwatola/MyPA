import uuid as uuid_pkg
from datetime import UTC, datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Query
from fastcrud import PaginatedListResponse, compute_offset, paginated_response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.ext.asyncio import AsyncSession

from ...api.dependencies import get_current_user
from ...core.chat.deletion import delete_conversations
from ...core.db.database import async_get_db
from ...core.exceptions.http_exceptions import NotFoundException
from ...core.llm.extraction import run_memory_extraction_pipeline
from ...crud.crud_memory_extraction_records import crud_memory_extraction_records
from ...schemas.memory_extraction_record import (
    MemoryDeleteAllRead,
    MemoryExtractionRecordRead,
    MemoryItemRead,
)

router = APIRouter(prefix="/memory", tags=["memory"])


class MemoryIngestRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source_type: Literal["conversation", "email", "calendar", "notion"]
    source_channel: Literal["in_app", "telegram"] | None = None
    content: Annotated[str, Field(min_length=1, examples=["Remind me to send the invoice to Acme by Friday."])]


@router.post("/ingest", response_model=list[MemoryExtractionRecordRead], status_code=201)
async def write_memory_ingest(
    payload: MemoryIngestRequest,
    current_user: Annotated[dict, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(async_get_db)],
) -> list[dict[str, Any]]:
    """The memories saved — an empty list when there was nothing worth keeping."""
    outcome = await run_memory_extraction_pipeline(
        db=db,
        user_id=current_user["id"],
        source_type=payload.source_type,
        source_channel=payload.source_channel,
        content=payload.content,
        sent_at=datetime.now(UTC),
    )
    return outcome.records


@router.get("", response_model=PaginatedListResponse[MemoryItemRead], status_code=200)
async def read_memory(
    current_user: Annotated[dict, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(async_get_db)],
    page: Annotated[int, Query(ge=1)] = 1,
    items_per_page: Annotated[int, Query(ge=1, le=100)] = 20,
) -> dict[str, Any]:
    """The current user's stored memory items, newest first — the Settings "Privacy" list."""
    crud_data = await crud_memory_extraction_records.get_multi(
        db=db,
        offset=compute_offset(page, items_per_page),
        limit=items_per_page,
        # arg-type ignore: FastCRUD types this slot against the CRUD's own Read schema;
        # MemoryItemRead just trims the SELECT to the list columns (same limitation other
        # call sites in this repo work around).
        schema_to_select=MemoryItemRead,  # type: ignore[arg-type]
        sort_columns=["created_at", "id"],
        sort_orders=["desc", "desc"],
        user_id=current_user["id"],
        superseded_at=None,  # replaced or retracted memories are hidden, not erased
    )
    return paginated_response(crud_data=crud_data, page=page, items_per_page=items_per_page)


@router.delete("", response_model=MemoryDeleteAllRead, status_code=200)
async def erase_all_memory(
    current_user: Annotated[dict, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(async_get_db)],
) -> dict[str, int]:
    """Clear my memory — hard-deletes every memory item and chat the user owns (embeddings and messages
    cascade at the DB). Tasks, goals, briefing rules and the account stay."""
    count = await crud_memory_extraction_records.count(db=db, user_id=current_user["id"])
    if count:
        await crud_memory_extraction_records.db_delete(
            db=db, allow_multiple=True, commit=False, user_id=current_user["id"]
        )
    conversations = await delete_conversations(db, current_user["id"])  # commits both
    return {"deleted": count, "conversations": conversations}


@router.delete("/{memory_id}", status_code=204)
async def erase_memory(
    memory_id: uuid_pkg.UUID,
    current_user: Annotated[dict, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(async_get_db)],
) -> None:
    """Hard-delete one memory item. Same opaque 404 whether it's missing or another user's —
    never reveals that someone else's item exists. Its embedding cascades at the DB."""
    item = await crud_memory_extraction_records.get(db=db, id=memory_id, user_id=current_user["id"])
    if not item:
        raise NotFoundException("Memory item not found.")

    await crud_memory_extraction_records.db_delete(db=db, id=memory_id)
