"""The tier-facing choke point every LLM call in the app goes through.

No `organization_id`/budget parameter — budget gating was deliberately not ported this
slice (see decisions-log.md). No tier-to-tier or provider-to-provider fallback: if a call
fails, it fails.
"""

import uuid as uuid_pkg

from ...schemas.llm_usage import LlmCallType
from ..config import settings
from ..db.database import local_session
from .deadline import call_timeout_seconds
from .provider import (
    LlmCompletionResult,
    LlmMessage,
    LlmProvider,
    LlmProviderCompletionRequest,
    LlmProviderResponseFormat,
    LlmTier,
    LlmToolChoice,
    ToolDefinition,
)
from .usage import record_usage, usage_today


class BudgetExceededError(Exception):
    """The user has spent at least their daily token cap; `complete()` refuses before the provider
    call (Feature 1.10.10.a). Background callers catch-and-defer; the chat path replies with a fixed
    limit message."""


async def _tokens_used_today(user_id: uuid_pkg.UUID) -> int:
    """Own short-lived session (same pattern as `record_usage`), so the cap gate needs no caller
    signature change. The ledger SUM is the source of truth — no separate counter."""
    async with local_session() as db:
        return (await usage_today(db, user_id)).tokens


class LlmService:
    def __init__(self, providers: dict[LlmTier, LlmProvider]):
        self._providers = providers

    async def complete(
        self,
        tier: LlmTier,
        messages: list[LlmMessage],
        *,
        user_id: uuid_pkg.UUID,
        call_type: LlmCallType,
        max_tokens: int | None = None,
        response_format: LlmProviderResponseFormat | None = None,
        tools: list[ToolDefinition] | None = None,
        tool_choice: LlmToolChoice | None = None,
        enforce_cap: bool = True,
    ) -> LlmCompletionResult:
        # `user_id` + `call_type` are required and keyword-only, so the type checker forces every
        # call site to attribute its usage — the gateway records one ledger row per real call here
        # (Feature 1.14), catching every retry with no per-site logic.
        # `enforce_cap=False` finishes work already in progress; the spend is still recorded.
        cap = settings.LLM_DAILY_TOKEN_CAP
        if enforce_cap and cap > 0 and await _tokens_used_today(user_id) >= cap:
            raise BudgetExceededError(f"user {user_id} reached the daily token cap ({cap})")

        provider = self._providers[tier]
        result = await provider.complete(
            LlmProviderCompletionRequest(
                messages=messages,
                max_tokens=max_tokens,
                response_format=response_format,
                tools=tools,
                tool_choice=tool_choice,
                timeout_seconds=call_timeout_seconds(),
            )
        )
        await record_usage(user_id=user_id, call_type=call_type, tier=tier, result=result)
        return result


# Built at startup in core/setup.py via build_llm_provider for each of the three tiers —
# same lifecycle pattern as core/utils/queue.py's `pool` global.
llm_service: LlmService | None = None
