"""The memory-extraction pipeline orchestrator.

Extraction uses the `high` tier — matches the reference's own choice for its closest
analog (per-chunk knowledge extraction), and MyPA's extraction accuracy directly drives
real task and goal creation, so it warrants the best-available tier by default.
"""

import uuid as uuid_pkg
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from ...crud.crud_embeddings import crud_embeddings
from ...crud.crud_goals import crud_goals
from ...crud.crud_memory_extraction_records import crud_memory_extraction_records
from ...crud.crud_tasks import crud_tasks
from ...schemas.embedding import EmbeddingCreate
from ...schemas.goal import GoalCreateInternal
from ...schemas.item_origin import ItemOrigin
from ...schemas.memory_extraction_record import (
    MemoryExtractionRecordCreate,
    MemoryExtractionRecordRead,
    MemoryExtractionResult,
)
from ...schemas.task import TaskCreateInternal
from ..config import settings
from ..goals.context import format_goals_for_prompt, load_open_goals, resolve_goal_link
from ..items.dedup import goal_dedup_spec, resolve_candidates, task_dedup_spec
from ..logger import logging
from . import service
from .embedding_model import embed_text
from .provider import LlmMessage, LlmProviderResponseFormat
from .validation_retry import run_with_validation_retry

logger = logging.getLogger(__name__)

# The extraction prompt + procedure version (engine-1 fix 7 / D-11): bump when SYSTEM_PROMPT, the
# extraction schema, or the pipeline's promotion rules change meaningfully, so every stored
# `memory_extraction_record` (and the engine's ai_decision_log row) traces to the exact behaviour
# that produced it. Mirrors AGENT_PROMPT_VERSION in core/llm/chat.py.
EXTRACTION_PROMPT_VERSION = "extraction@2"

# Goals are auto-created only from chat and email — never calendar (decisions-log.md
# 2026-09-24), and never from `POST /memory/ingest` with `source_type="notion"` (Notion
# goals come only through core/notion/persistence.py).
GOAL_SOURCE_TYPES = ("conversation", "email")

SYSTEM_PROMPT = (
    "You extract structured memory from a single piece of user content for a personal "
    "assistant app. Score each candidate task's confidence honestly — reserve high confidence "
    "(>= 0.7) for unambiguous commitments with a clear owner/due date; use lower confidence for "
    "vague or possibly-not-actionable mentions. Score each goal's confidence the same honest way — "
    "reserve >= 0.7 for a clearly stated, lasting aim the user holds, not a passing remark; set a "
    "goal's target_date only if a real date is stated. If the user's open goals are listed, do not "
    "extract a goal that is already on that list, and for each task set goal_ref to the number of "
    "the listed goal it clearly serves, with an honest goal_link_confidence; leave both empty if "
    "you're unsure, and never refer to a goal that isn't listed. For each task and goal, set evidence to "
    "the shortest verbatim phrase from the content that makes it one (200 characters at most)."
)

EXTRACTION_RESPONSE_FORMAT = LlmProviderResponseFormat(
    name="record_memory_extraction",
    schema_=MemoryExtractionResult.model_json_schema(),
)


async def call_extraction_llm(
    user_id: uuid_pkg.UUID, content: str, open_goals: list[dict[str, Any]]
) -> MemoryExtractionResult:
    assert service.llm_service is not None, "llm_service not initialized — call build_llm_service() at startup first."
    if open_goals:
        content = f"{content}\n\nThe user's open goals:\n{format_goals_for_prompt(open_goals)}"
    return await run_with_validation_retry(
        llm_service=service.llm_service,
        tier="high",
        messages=[
            LlmMessage(role="system", content=SYSTEM_PROMPT),
            LlmMessage(role="user", content=content),
        ],
        response_format=EXTRACTION_RESPONSE_FORMAT,
        validate=MemoryExtractionResult.model_validate_json,
        user_id=user_id,
        call_type="extraction",
    )


async def run_memory_extraction_pipeline(
    db: AsyncSession,
    user_id: uuid_pkg.UUID,
    source_type: str,
    source_channel: str | None,
    content: str,
    embed: bool = True,
    origin: ItemOrigin | None = None,
) -> dict[str, Any]:
    """`embed=False` skips the embedding step — used by calendar ingestion (no similarity
    search need for event content, see decisions-log.md). Every existing call site is
    unchanged by this default; only `process_calendar_webhook` passes `embed=False`.

    `origin` (1.17) is the source each created task/goal points back to; each gets a copy with that
    candidate's own evidence quote and confidence. A near-duplicate that only fills an existing item's
    blanks never touches its origin (`origin` isn't a dedup fillable field), so the first source wins."""
    # Trim overlong input from the START, keeping the most recent tail (engine-1 fix 1 / N-52): a
    # batched conversation or a long email can exceed the model's useful window, and the recent end
    # carries the live commitments. Still one call — only the input is bounded.
    if len(content) > settings.EXTRACTION_MAX_INPUT_CHARS:
        logger.info(
            f"Extraction input trimmed from {len(content)} to {settings.EXTRACTION_MAX_INPUT_CHARS} chars "
            f"(source={source_type})."
        )
        content = content[-settings.EXTRACTION_MAX_INPUT_CHARS :]

    # Loaded before the call: the prompt lists them so the AI can link a task to one.
    open_goals = await load_open_goals(db, user_id)
    result = await call_extraction_llm(user_id, content, open_goals)
    if source_type == "notion":  # raw Notion text is never persisted, not even as a quote
        for task in result.tasks:
            task.evidence = None
        for goal in result.goals:
            goal.evidence = None

    # Resolved before the record is written, so the stored `tasks` JSONB shows which
    # links were accepted. Unsure links are never saved (Feature 1.11 will ask).
    for candidate in result.tasks:
        candidate.goal_id = resolve_goal_link(candidate.goal_ref, candidate.goal_link_confidence, open_goals)

    # One transaction for every write below (all `commit=False`, one `db.commit()` at the
    # end) — otherwise a failure partway through (e.g. the 2nd of 3 task creates) would
    # leave earlier writes permanently committed while the caller sees the call as failed.
    try:
        record = await crud_memory_extraction_records.create(
            db=db,
            object=MemoryExtractionRecordCreate(
                user_id=user_id,
                source_type=source_type,  # type: ignore[arg-type]
                source_channel=source_channel,  # type: ignore[arg-type]
                summary=result.summary,
                entities=result.entities,
                relationships=result.relationships,
                goals=result.goals,
                preferences=result.preferences,
                tasks=result.tasks,
                prompt_version=EXTRACTION_PROMPT_VERSION,
            ),
            schema_to_select=MemoryExtractionRecordRead,
            commit=False,
        )

        if embed:
            embedding_vector = await embed_text(result.summary)
            await crud_embeddings.create(
                db=db,
                object=EmbeddingCreate(memory_record_id=record["id"], embedding=embedding_vector),
                commit=False,
            )

        # Low/medium-confidence candidates are not silently dropped or auto-created — they
        # stay only in the persisted record's `tasks`/`goals` JSONB above; nothing promotes
        # them to a real row yet (no interrupt/confirm mechanism exists — Feature 1.11,
        # later). Confident ones go through near-duplicate dedup first (core/items/dedup.py),
        # whose fill-blank updates join this same transaction.
        goals_promoted = 0
        if source_type in GOAL_SOURCE_TYPES:
            confident_goals = [goal for goal in result.goals if goal.confidence >= settings.CONFIDENCE_THRESHOLD]
            resolved_goals = await resolve_candidates(db, goal_dedup_spec(), user_id, confident_goals)
            goals_promoted = len(resolved_goals)
            for goal in resolved_goals:
                await crud_goals.create(
                    db=db,
                    object=GoalCreateInternal(
                        user_id=user_id,
                        title=goal.title,
                        description=goal.description,
                        horizon=goal.horizon,
                        target_date=goal.target_date,
                        source=source_type,  # type: ignore[arg-type]
                        memory_record_id=record["id"],
                        origin=_candidate_origin(origin, goal.evidence, goal.confidence),
                    ),
                    commit=False,
                )

        confident = [candidate for candidate in result.tasks if candidate.confidence >= settings.CONFIDENCE_THRESHOLD]
        resolved_tasks = await resolve_candidates(db, task_dedup_spec(), user_id, confident)
        for candidate in resolved_tasks:
            await crud_tasks.create(
                db=db,
                object=TaskCreateInternal(
                    user_id=user_id,
                    title=candidate.title,
                    description=candidate.description,
                    due_date=candidate.due_date,
                    urgency=candidate.urgency,
                    effort_level=candidate.effort_level,
                    source=source_type,  # type: ignore[arg-type]
                    memory_record_id=record["id"],
                    # An AI link never sets goal_id_manually_set — only a user choice is sticky.
                    goal_id=candidate.goal_id,
                    origin=_candidate_origin(origin, candidate.evidence, candidate.confidence),
                ),
                commit=False,
            )
    except Exception:
        logger.exception(f"Extraction pipeline failed for user {user_id} (source={source_type}).")
        await db.rollback()
        raise

    await db.commit()
    goal_links = sum(1 for candidate in result.tasks if candidate.goal_id is not None)
    logger.info(
        f"Extraction pipeline ran for user {user_id}: source={source_type}, "
        f"tasks {len(resolved_tasks)}/{len(result.tasks)} promoted, "
        f"goals {goals_promoted}/{len(result.goals)} promoted, goal_links={goal_links}."
    )
    return record


def _candidate_origin(origin: ItemOrigin | None, evidence: str | None, confidence: float) -> dict[str, Any] | None:
    if origin is None:
        return None
    # model_validate, not model_copy: the excerpt cap is a validator.
    return ItemOrigin.model_validate({**origin.model_dump(), "excerpt": evidence, "confidence": confidence}).as_json()
