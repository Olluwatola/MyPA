"""Onboarding: bulk-ingestion kickoff/resume, status polling, and goal-suggestion
submission. See `core/integrations/onboarding.py` for the shared trigger helper both
`run_onboarding` and the OAuth callback call, and `core/integrations/jobs.py` for the
actual bulk-ingestion job."""

from datetime import UTC, datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.ext.asyncio import AsyncSession

from ...core.db.database import async_get_db
from ...core.exceptions.http_exceptions import BadRequestException
from ...core.goals.onboarding import resolve_checked_suggestions
from ...core.integrations.onboarding import trigger_onboarding_run
from ...crud.crud_goals import crud_goals
from ...crud.crud_users import crud_users
from ...schemas.goal import GoalCreateInternal, GoalRead, SuggestedGoal
from ...schemas.item_origin import ItemOrigin
from ...schemas.user import OnboardingStatusRead
from ..dependencies import get_current_user

router = APIRouter(prefix="/onboarding", tags=["onboarding"])


class OnboardingGoalsSubmitRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    checked_suggestions: list[SuggestedGoal] = Field(default_factory=list)
    additional_goals: list[SuggestedGoal] = Field(default_factory=list)


@router.post("/run", response_model=OnboardingStatusRead, status_code=202)
async def run_onboarding(
    current_user: Annotated[dict, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(async_get_db)],
) -> dict[str, Any]:
    """Same action serves the first automatic run (fired from the OAuth callback) and any
    later resume — always regenerates and overwrites the prior suggestion set. Refused once
    onboarding is finished (re-running it from Settings is out of scope)."""
    if current_user["onboarding_status"] == "completed":
        raise BadRequestException("Onboarding is already finished.")

    await trigger_onboarding_run(db, current_user["id"])
    return {"onboarding_status": "pending", "onboarding_suggested_goals": None, "onboarding_completed_at": None}


@router.get("/status", response_model=OnboardingStatusRead, status_code=200)
async def get_onboarding_status(current_user: Annotated[dict, Depends(get_current_user)]) -> dict[str, Any]:
    """`get_current_user` already returns the full raw dict including the three
    onboarding columns — no extra DB round trip needed."""
    return current_user


@router.post("/proceed", response_model=OnboardingStatusRead, status_code=200)
async def proceed_onboarding(
    current_user: Annotated[dict, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(async_get_db)],
) -> dict[str, Any]:
    """Lets the user into the app without finishing goal synthesis. Sets
    `onboarding_completed_at` (the app gate — see auth/redirects on the frontend) but
    deliberately leaves `onboarding_status` alone: a synthesis run that finishes afterward
    still satisfies the `pending` guard in `_write_onboarding_result_if_pending`, so its
    suggestions land and the user confirms them later from Settings. Idempotent — the first
    call wins so the real "entered app" time is preserved."""
    completed_at = current_user["onboarding_completed_at"]
    if completed_at is None:
        completed_at = datetime.now(UTC)
        await crud_users.update(db=db, object={"onboarding_completed_at": completed_at}, id=current_user["id"])
    return {**current_user, "onboarding_completed_at": completed_at}


@router.post("/goals", response_model=list[GoalRead], status_code=201)
async def submit_onboarding_goals(
    payload: OnboardingGoalsSubmitRequest,
    current_user: Annotated[dict, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(async_get_db)],
) -> list[dict[str, Any]]:
    """Zero items in both lists is valid (onboarding is optional per-item) — still marks
    `completed`. `memory_record_id` stays `NULL` for every suggestion-derived goal —
    synthesis spans many extraction records, not one FK-able one.

    A checked suggestion the user already has a goal for is not created again (its open
    match gets its blanks filled instead — core/goals/onboarding.py), so the response lists
    only newly created goals. Typed `additional_goals` are not deduped: like `POST /goals`,
    the user typed them on purpose.

    This is the explicit "confirm my goals" action, reached from the wizard's goals step
    (at `ready`) and from the Settings goal-synthesis section. Submitting with no items is
    valid and still marks `completed` (confirming an empty set). To enter the app *without*
    confirming — leaving synthesis running — use `/proceed` instead."""
    onboarding_status = current_user["onboarding_status"]
    if onboarding_status == "completed":
        raise BadRequestException("Onboarding is already finished.")
    if payload.checked_suggestions and onboarding_status != "ready":
        raise BadRequestException("There are no suggested goals to accept yet.")

    created: list[dict[str, Any]] = []
    try:
        to_create = await resolve_checked_suggestions(db, current_user["id"], payload.checked_suggestions)
        for suggestion in to_create:
            created.append(
                await crud_goals.create(
                    db=db,
                    object=GoalCreateInternal(
                        user_id=current_user["id"],
                        title=suggestion.title,
                        description=suggestion.description,
                        horizon=suggestion.horizon,
                        source="conversation",
                        # shortcut: no source ref — synthesis clusters many summaries and doesn't carry
                        # their record ids; carry the cluster's record ids if a link back is wanted.
                        origin=ItemOrigin(kind="onboarding", occurred_at=datetime.now(UTC)).as_json(),
                    ),
                    schema_to_select=GoalRead,
                    commit=False,
                )
            )
        for extra in payload.additional_goals:
            created.append(
                await crud_goals.create(
                    db=db,
                    object=GoalCreateInternal(
                        user_id=current_user["id"],
                        title=extra.title,
                        description=extra.description,
                        horizon=extra.horizon,
                        source="manual",
                    ),
                    schema_to_select=GoalRead,
                    commit=False,
                )
            )

        await crud_users.update(
            db=db,
            object={
                "onboarding_status": "completed",
                "onboarding_suggested_goals": None,
                # Preserve an earlier "entered app" time set by /proceed, so confirming
                # suggestions from Settings doesn't rewrite it to now.
                "onboarding_completed_at": current_user["onboarding_completed_at"] or datetime.now(UTC),
            },
            id=current_user["id"],
        )
    except Exception:
        await db.rollback()
        raise

    await db.commit()
    return created
