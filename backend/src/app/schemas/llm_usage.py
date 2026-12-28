import uuid as uuid_pkg
from datetime import datetime
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict

# The one canonical list of what an LLM call is attributed to. Required on `LlmService.complete`,
# so the type checker forces every call site (current and future) to supply it — silent
# unattributed usage is the one failure a billing ledger must not allow.
LlmCallType = Literal[
    "extraction",
    "memory_judge",
    "duplicate_judge",
    "conversation",
    "briefing",
    "briefing_follow_up",
    "agent",
    "notion_classification",
    "notion_initial_extraction",
    "notion_clarification",
    "onboarding_synthesis",
    "task_field_guess",
    "goal_horizon_guess",
]


class LlmUsageBase(BaseModel):
    call_type: str
    tier: str
    provider: str
    model: str
    prompt_tokens: int
    completion_tokens: int
    total_tokens: int
    cost_usd: Decimal
    price_version: str


class LlmUsageCreateInternal(LlmUsageBase):
    """Written by `core/llm/usage.py:record_usage`. No public create schema — the ledger is
    only ever appended to in-process, never over a route."""

    user_id: uuid_pkg.UUID


class LlmUsageUpdate(BaseModel):
    """Stub for FastCRUD's generic signature — the ledger is append-only, never updated."""

    model_config = ConfigDict(extra="forbid")


class LlmUsageUpdateInternal(LlmUsageUpdate):
    pass


class LlmUsageDelete(BaseModel):
    """Stub — no delete path (rows cascade with the user; append-only otherwise)."""

    model_config = ConfigDict(extra="forbid")


class LlmUsageRead(LlmUsageBase):
    id: uuid_pkg.UUID
    user_id: uuid_pkg.UUID
    created_at: datetime


class UsageBreakdownRow(BaseModel):
    """One (tier, model) group within a period: its summed tokens and cost."""

    tier: str
    model: str
    total_tokens: int
    total_cost_usd: Decimal


class UsagePeriodSummary(BaseModel):
    total_tokens: int
    total_cost_usd: Decimal
    by_model: list[UsageBreakdownRow]


class UsageSummaryRead(BaseModel):
    """`GET /usage` response: the caller's (or a queried user's) totals for today and this
    month, each with a per-tier/model breakdown."""

    user_id: uuid_pkg.UUID
    today: UsagePeriodSummary
    month: UsagePeriodSummary


class UsageToday(BaseModel):
    """The small shape 1.11's daily-cap gate consults via `usage_today` (the one forward hook)."""

    tokens: int
    cost_usd: Decimal
