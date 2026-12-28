import uuid as uuid_pkg
from datetime import date, datetime
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from ..core.schemas import PersistentDeletion, TimestampSchema, UUIDSchema
from .item_origin import ItemOrigin

GoalSource = Literal["manual", "conversation", "email", "calendar", "notion"]
GoalStatus = Literal["open", "paused", "done", "dropped"]
GoalHorizon = Literal["short_term", "long_term"]


class GoalBase(BaseModel):
    title: Annotated[str, Field(min_length=1, max_length=255)]
    description: str | None = None
    horizon: GoalHorizon | None = None
    target_date: date | None = None


class Goal(TimestampSchema, GoalBase, UUIDSchema, PersistentDeletion):
    """Full internal shape — never returned directly from a route."""

    user_id: uuid_pkg.UUID
    source: GoalSource
    status: GoalStatus = "open"
    memory_record_id: uuid_pkg.UUID | None = None
    title_manually_set: bool = False
    description_manually_set: bool = False
    origin: ItemOrigin | None = None


class GoalRead(BaseModel):
    id: uuid_pkg.UUID
    title: str
    description: str | None = None
    status: GoalStatus
    source: GoalSource
    horizon: GoalHorizon | None = None
    horizon_reason: str | None = None  # the AI/short-circuit's one-line reason (1.10.13), shown on hover
    target_date: date | None = None
    memory_record_id: uuid_pkg.UUID | None = None
    created_at: datetime
    # Shown as a pin in the UI: "You set this — the assistant won't change it".
    title_manually_set: bool = False
    description_manually_set: bool = False
    origin: ItemOrigin | None = None  # where it came from (1.17); null for manual goals


class GoalCreate(GoalBase):
    """Public input for `POST /goals`. `horizon: None` means "left empty — let the AI guess
    in the background" (core/goals/jobs.py). `source` is server-set (`"manual"`), never
    client-supplied."""

    model_config = ConfigDict(extra="forbid")


class GoalCreateInternal(GoalBase):
    user_id: uuid_pkg.UUID
    source: GoalSource
    memory_record_id: uuid_pkg.UUID | None = None
    origin: dict[str, Any] | None = None  # ItemOrigin.as_json()


class GoalUpdate(BaseModel):
    """Public input for `PATCH /goals/{id}`. `status` is deliberately absent — it changes
    only through `PATCH /goals/{id}/status`, the one place that enqueues Notion sync. An
    explicit `null` clears `description`/`horizon`/`target_date`, but is rejected for the
    non-nullable `title`."""

    model_config = ConfigDict(extra="forbid")

    title: Annotated[str | None, Field(min_length=1, max_length=255, default=None)]
    description: str | None = None
    horizon: GoalHorizon | None = None
    target_date: date | None = None

    @model_validator(mode="after")
    def reject_null_title(self) -> "GoalUpdate":
        if "title" in self.model_fields_set and self.title is None:
            raise ValueError("title cannot be null")
        return self


class GoalUpdateInternal(GoalUpdate):
    updated_at: datetime
    # Sticky-override flags, set alongside a user edit of the matching field (see
    # core/items/sticky.py). Never instantiated — internal `.update()` calls pass a plain
    # dict (decisions-log.md, 2026-09-09).
    title_manually_set: bool | None = None
    description_manually_set: bool | None = None


class GoalDelete(BaseModel):
    """Defined for FastCRUD's generic signature. `crud_goals.delete()` is a soft delete
    (goals carry `is_deleted`/`deleted_at`)."""

    model_config = ConfigDict(extra="forbid")


class GoalDeletedRead(BaseModel):
    """Response shape for `DELETE /goals/{id}`."""

    message: str


class GoalHorizonGuess(BaseModel):
    """LLM structured output for the manual-create horizon guess (core/goals/jobs.py). Also the
    in-code shape the `target_date` short-circuit returns (1.10.13). `horizon_reason` is a one-line
    grounded explanation surfaced on hover/detail."""

    horizon: GoalHorizon | None = None
    horizon_reason: str | None = None


# -------------- onboarding goal-suggestion shapes --------------
class SuggestedGoal(BaseModel):
    """The one canonical shape for: the synthesis LLM's structured output, the JSONB
    persisted on `users.onboarding_suggested_goals`, and what the client posts to
    `POST /onboarding/goals`."""

    title: Annotated[str, Field(min_length=1, max_length=255)]
    description: str | None = None
    horizon: GoalHorizon | None = None
    # Set by the downstream classify pass (core/goals/onboarding.py) when this candidate
    # near-duplicates one of the user's OPEN goals: the checklist shows it as "extend goal X"
    # and the apply path enriches that goal instead of creating a new one (1.10.9 / N-56). The
    # synthesis model never fills it; it round-trips through the JSONB + client POST, so the
    # apply path re-validates it is the user's own open goal before trusting it.
    extends_goal_id: uuid_pkg.UUID | None = None


class SynthesisGoal(SuggestedGoal):
    """What the synthesis model returns; `items` (the summaries it rests on) is checked, then dropped."""

    items: list[int] = Field(default_factory=list)


class GoalSynthesisResult(BaseModel):
    suggested_goals: list[SynthesisGoal] = Field(default_factory=list)
