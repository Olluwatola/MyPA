"""Semantic search over past memory-extraction summaries.

Raw SQLAlchemy `select()`, not FastCRUD's generic query builder — FastCRUD's generic
query builder doesn't support ordering by a vector-distance expression.
"""

import uuid as uuid_pkg

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from ...models.embedding import Embedding
from ...models.memory_extraction_record import MemoryExtractionRecord
from ..config import settings
from .embedding_model import embed_text


async def search_similar_memories(
    db: AsyncSession,
    user_id: uuid_pkg.UUID,
    query_text: str,
    top_k: int | None = None,
    *,
    replaceable_only: bool = False,
) -> list[MemoryExtractionRecord]:
    top_k = top_k or settings.MEMORY_RETRIEVAL_TOP_K
    query_vector = await embed_text(query_text)
    distance = Embedding.embedding.cosine_distance(query_vector)

    stmt = (
        select(MemoryExtractionRecord)
        .join(Embedding, Embedding.memory_record_id == MemoryExtractionRecord.id)
        .where(
            MemoryExtractionRecord.user_id == user_id,
            MemoryExtractionRecord.superseded_at.is_(None),
            distance <= settings.MEMORY_MAX_COSINE_DISTANCE,
        )
        .order_by(distance)
        .limit(top_k)
    )
    if replaceable_only:
        # What a chat statement may update or delete: the user's own chat memories that no task or
        # goal hangs off. Email can never replace something the user said, and vice versa.
        stmt = stmt.where(
            MemoryExtractionRecord.source_type == "conversation",
            func.jsonb_array_length(MemoryExtractionRecord.tasks) == 0,
            func.jsonb_array_length(MemoryExtractionRecord.goals) == 0,
        )
    result = await db.execute(stmt)
    return list(result.scalars().all())
