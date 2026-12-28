"""The token + cost ledger: the one write path and the read helpers (Feature 1.14).

`record_usage` is called by `LlmService.complete` after every real provider call. It opens its
OWN short-lived session and commits immediately, OUTSIDE the caller's transaction — the tokens
were spent whether or not the caller's business work commits, and a ledger-write failure must
never sink the user's actual reply (same principle as the extraction try/except in telegram/jobs).

shortcut: a DB hiccup drops that one row with no retry/outbox — acceptable at MVP scale; upgrade
to an outbox if lost rows ever matter for real invoicing.
"""

import uuid as uuid_pkg
from datetime import UTC, datetime
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from ...crud.crud_llm_usage import crud_llm_usage
from ...models.llm_usage import LlmUsage
from ...schemas.llm_usage import (
    LlmCallType,
    LlmUsageCreateInternal,
    UsageBreakdownRow,
    UsagePeriodSummary,
    UsageToday,
)
from ..db.database import local_session
from ..logger import logging
from .pricing import PRICE_VERSION, cost_for
from .provider import LlmCompletionResult, LlmTier

logger = logging.getLogger(__name__)


async def record_usage(
    user_id: uuid_pkg.UUID, call_type: LlmCallType, tier: LlmTier, result: LlmCompletionResult
) -> None:
    """Write one immutable ledger row for a completed provider call. Never raises — a failure
    is logged and swallowed so it cannot fail the user's work."""
    try:
        prompt_tokens = result.usage.prompt_tokens
        completion_tokens = result.usage.completion_tokens
        cost, price_version = result.usage.cost_usd, "openrouter"
        if cost is None:
            cost, price_version = cost_for(result.model, prompt_tokens, completion_tokens), PRICE_VERSION
        async with local_session() as db:
            await crud_llm_usage.create(
                db=db,
                object=LlmUsageCreateInternal(
                    user_id=user_id,
                    call_type=call_type,
                    tier=tier,
                    provider=result.provider,
                    model=result.model,
                    prompt_tokens=prompt_tokens,
                    completion_tokens=completion_tokens,
                    total_tokens=prompt_tokens + completion_tokens,
                    cost_usd=cost,
                    price_version=price_version,
                ),
            )
    except Exception:
        logger.exception("Failed to record LLM usage for user %s (call_type=%s)", user_id, call_type)


async def _period_summary(db: AsyncSession, user_id: uuid_pkg.UUID, since: datetime) -> UsagePeriodSummary:
    """One indexed SUM/GROUP BY over `llm_usage` for one user since `since`. Raw rows, aggregated
    on read — fine at this scale; rollup tables only when a real number says so."""
    rows = (
        await db.execute(
            select(
                LlmUsage.tier,
                LlmUsage.model,
                func.coalesce(func.sum(LlmUsage.total_tokens), 0),
                func.coalesce(func.sum(LlmUsage.cost_usd), 0),
            )
            .where(LlmUsage.user_id == user_id, LlmUsage.created_at >= since)
            .group_by(LlmUsage.tier, LlmUsage.model)
        )
    ).all()

    by_model = [
        UsageBreakdownRow(tier=tier, model=model, total_tokens=tokens, total_cost_usd=cost)
        for tier, model, tokens, cost in rows
    ]
    return UsagePeriodSummary(
        total_tokens=sum(row.total_tokens for row in by_model),
        total_cost_usd=sum((row.total_cost_usd for row in by_model), Decimal(0)),
        by_model=by_model,
    )


def _utc_day_start(now: datetime) -> datetime:
    return now.replace(hour=0, minute=0, second=0, microsecond=0)


async def summarize_today(db: AsyncSession, user_id: uuid_pkg.UUID) -> UsagePeriodSummary:
    return await _period_summary(db, user_id, _utc_day_start(datetime.now(UTC)))


async def summarize_month(db: AsyncSession, user_id: uuid_pkg.UUID) -> UsagePeriodSummary:
    month_start = _utc_day_start(datetime.now(UTC)).replace(day=1)
    return await _period_summary(db, user_id, month_start)


async def usage_today(db: AsyncSession, user_id: uuid_pkg.UUID) -> UsageToday:
    """The forward hook 1.11's daily-cap gate reads. UTC-day grain (the cap is a coarse gate; a
    per-user-zone day can follow if 1.11 needs it)."""
    summary = await summarize_today(db, user_id)
    return UsageToday(tokens=summary.total_tokens, cost_usd=summary.total_cost_usd)
