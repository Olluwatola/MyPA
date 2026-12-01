"""Fake LlmProvider implementations (plain classes conforming to the Protocol,
not the real HTTP adapters) assigned to high/medium/low.

`record_usage` (the ledger write the gateway fires, Feature 1.14) is patched out here — it
opens its own DB session, which these pure-unit tests don't have — and asserted on instead."""

from unittest.mock import AsyncMock, patch

import pytest
from uuid6 import uuid7

from src.app.core.llm.provider import LlmCompletionResult, LlmMessage, LlmProviderCompletionRequest, LlmUsage
from src.app.core.llm.service import BudgetExceededError, LlmService


class FakeProvider:
    def __init__(self, provider_name: str, raise_error: Exception | None = None):
        self.provider_name = provider_name
        self.raise_error = raise_error
        self.received_request: LlmProviderCompletionRequest | None = None

    async def complete(self, request: LlmProviderCompletionRequest) -> LlmCompletionResult:
        self.received_request = request
        if self.raise_error:
            raise self.raise_error
        return LlmCompletionResult(
            text=f"response from {self.provider_name}",
            model="fake-model",
            provider=self.provider_name,
            usage=LlmUsage(prompt_tokens=1, completion_tokens=1),
        )


class TestLlmService:
    @pytest.mark.asyncio
    async def test_complete_calls_the_requested_tier_only_and_records_usage(self):
        high, medium, low = FakeProvider("high"), FakeProvider("medium"), FakeProvider("low")
        service = LlmService(providers={"high": high, "medium": medium, "low": low})
        user_id = uuid7()

        with patch("src.app.core.llm.service.record_usage", new=AsyncMock()) as record:
            result = await service.complete(
                tier="high", messages=[LlmMessage(role="user", content="hi")], user_id=user_id, call_type="extraction"
            )

        assert result.text == "response from high"
        assert high.received_request is not None
        assert medium.received_request is None
        assert low.received_request is None
        # One ledger row per real call, attributed to the caller, at the gateway.
        record.assert_awaited_once_with(user_id=user_id, call_type="extraction", tier="high", result=result)

    @pytest.mark.asyncio
    async def test_provider_error_propagates_unchanged_no_fallback(self):
        error = RuntimeError("provider exploded")
        high = FakeProvider("high", raise_error=error)
        service = LlmService(providers={"high": high})

        with patch("src.app.core.llm.service.record_usage", new=AsyncMock()):
            with pytest.raises(RuntimeError, match="provider exploded"):
                await service.complete(
                    tier="high", messages=[LlmMessage(role="user", content="hi")], user_id=uuid7(), call_type="agent"
                )


class TestDailyTokenCap:
    """The cap gate (Feature 1.10.10.a): refuse at/over the cap before the provider call; `_tokens_used_today`
    is patched so these stay DB-free (it opens its own session against the 1.14 ledger)."""

    def _service(self):
        return LlmService(providers={"high": FakeProvider("high")})

    async def _complete(self, service):
        return await service.complete(
            tier="high", messages=[LlmMessage(role="user", content="hi")], user_id=uuid7(), call_type="agent"
        )

    @pytest.mark.asyncio
    async def test_over_cap_refuses_before_provider_call(self):
        service = self._service()
        with (
            patch("src.app.core.llm.service.settings.LLM_DAILY_TOKEN_CAP", 1000),
            patch("src.app.core.llm.service._tokens_used_today", new=AsyncMock(return_value=1000)),
            patch("src.app.core.llm.service.record_usage", new=AsyncMock()) as record,
        ):
            with pytest.raises(BudgetExceededError):
                await self._complete(service)
        # Refused before the provider was touched and nothing was recorded.
        assert service._providers["high"].received_request is None
        record.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_under_cap_passes(self):
        service = self._service()
        with (
            patch("src.app.core.llm.service.settings.LLM_DAILY_TOKEN_CAP", 1000),
            patch("src.app.core.llm.service._tokens_used_today", new=AsyncMock(return_value=999)),
            patch("src.app.core.llm.service.record_usage", new=AsyncMock()),
        ):
            result = await self._complete(service)
        assert result.text == "response from high"

    @pytest.mark.asyncio
    async def test_cap_zero_never_triggers_and_never_reads_usage(self):
        service = self._service()
        with (
            patch("src.app.core.llm.service.settings.LLM_DAILY_TOKEN_CAP", 0),
            patch("src.app.core.llm.service._tokens_used_today", new=AsyncMock()) as used,
            patch("src.app.core.llm.service.record_usage", new=AsyncMock()),
        ):
            result = await self._complete(service)
        assert result.text == "response from high"
        used.assert_not_awaited()  # short-circuited, so no ledger SUM on the hot path when disabled
