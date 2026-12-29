"""Ledger write (record_usage), the period aggregation, and the GET /usage superuser gate —
all with a mocked DB, no live Postgres needed."""

from contextlib import asynccontextmanager
from decimal import Decimal
from unittest.mock import AsyncMock, Mock, patch

import pytest
from uuid6 import uuid7

from src.app.api.v1.usage import read_usage
from src.app.core.exceptions.http_exceptions import ForbiddenException
from src.app.core.llm import usage as usage_module
from src.app.core.llm.provider import LlmCompletionResult, LlmUsage
from src.app.core.llm.usage import record_usage, usage_today


def _result(model: str = "gpt-5", prompt: int = 1_000_000, completion: int = 1_000_000) -> LlmCompletionResult:
    return LlmCompletionResult(
        text="x", model=model, provider="openai", usage=LlmUsage(prompt_tokens=prompt, completion_tokens=completion)
    )


class TestRecordUsage:
    @pytest.mark.asyncio
    async def test_writes_one_row_with_computed_cost_and_price_version(self):
        created = AsyncMock()

        @asynccontextmanager
        async def fake_session():
            yield Mock()

        with (
            patch.object(usage_module, "local_session", fake_session),
            patch.object(usage_module.crud_llm_usage, "create", created),
        ):
            await record_usage(user_id=uuid7(), call_type="agent", tier="medium", result=_result())

        obj = created.call_args.kwargs["object"]
        assert obj.total_tokens == 2_000_000
        assert obj.cost_usd == Decimal("11.25")  # gpt-5: 1M in @1.25 + 1M out @10
        assert obj.provider == "openai"
        assert obj.price_version == usage_module.PRICE_VERSION

    @pytest.mark.asyncio
    async def test_db_failure_is_swallowed_not_raised(self):
        @asynccontextmanager
        async def boom():
            raise RuntimeError("db down")
            yield  # pragma: no cover

        with patch.object(usage_module, "local_session", boom):
            # Must not raise — a ledger failure can never sink the user's actual work.
            await record_usage(user_id=uuid7(), call_type="agent", tier="low", result=_result())


class TestUsageToday:
    @pytest.mark.asyncio
    async def test_sums_grouped_rows(self):
        db = Mock()
        rows = Mock()
        rows.all.return_value = [
            ("medium", "gpt-5", 2_000_000, Decimal("11.25")),
            ("low", "llama3.1:8b", 500, Decimal(0)),
        ]
        db.execute = AsyncMock(return_value=rows)

        today = await usage_today(db, uuid7())

        assert today.tokens == 2_000_500
        assert today.cost_usd == Decimal("11.25")


class TestReadUsageEndpoint:
    def _db_with_no_rows(self) -> Mock:
        db = Mock()
        empty = Mock()
        empty.all.return_value = []
        db.execute = AsyncMock(return_value=empty)
        return db

    @pytest.mark.asyncio
    async def test_non_superuser_querying_another_user_is_forbidden(self):
        current = {"id": uuid7(), "is_superuser": False}
        with pytest.raises(ForbiddenException):
            await read_usage(current_user=current, db=self._db_with_no_rows(), user_id=uuid7())

    @pytest.mark.asyncio
    async def test_self_query_is_allowed(self):
        me = uuid7()
        result = await read_usage(
            current_user={"id": me, "is_superuser": False}, db=self._db_with_no_rows(), user_id=me
        )
        assert result.user_id == me

    @pytest.mark.asyncio
    async def test_superuser_can_query_another_user(self):
        other = uuid7()
        result = await read_usage(
            current_user={"id": uuid7(), "is_superuser": True}, db=self._db_with_no_rows(), user_id=other
        )
        assert result.user_id == other


class TestReportedCost:
    @pytest.mark.parametrize(
        ("reported", "stored", "version"),
        [
            (Decimal("0.0123"), Decimal("0.0123"), "openrouter"),
            (Decimal(0), Decimal(0), "openrouter"),
            (None, Decimal("11.25"), usage_module.PRICE_VERSION),
        ],
    )
    @pytest.mark.asyncio
    async def test_the_charge_in_the_reply_wins_over_the_price_table(self, reported, stored, version):
        created = AsyncMock()

        @asynccontextmanager
        async def fake_session():
            yield Mock()

        result = _result()
        result.usage.cost_usd = reported
        with (
            patch.object(usage_module, "local_session", fake_session),
            patch.object(usage_module.crud_llm_usage, "create", created),
        ):
            await record_usage(user_id=uuid7(), call_type="agent", tier="medium", result=result)

        obj = created.call_args.kwargs["object"]
        assert (obj.cost_usd, obj.price_version) == (stored, version)
