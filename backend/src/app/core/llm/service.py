"""The tier-facing choke point every LLM call in the app goes through.

No `organization_id`/budget parameter — budget gating was deliberately not ported this
slice (see decisions-log.md). No tier-to-tier or provider-to-provider fallback: if a call
fails, it fails.
"""

import uuid as uuid_pkg

from ...schemas.llm_usage import LlmCallType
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
from .usage import record_usage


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
    ) -> LlmCompletionResult:
        # `user_id` + `call_type` are required and keyword-only, so the type checker forces every
        # call site to attribute its usage — the gateway records one ledger row per real call here
        # (Feature 1.14), catching every retry with no per-site logic.
        provider = self._providers[tier]
        result = await provider.complete(
            LlmProviderCompletionRequest(
                messages=messages,
                max_tokens=max_tokens,
                response_format=response_format,
                tools=tools,
                tool_choice=tool_choice,
            )
        )
        await record_usage(user_id=user_id, call_type=call_type, tier=tier, result=result)
        return result


# Built at startup in core/setup.py via build_llm_provider for each of the three tiers —
# same lifecycle pattern as core/utils/queue.py's `pool` global.
llm_service: LlmService | None = None
