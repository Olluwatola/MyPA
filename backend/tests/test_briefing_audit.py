"""Unit test for the briefing's two logging-service writes (Feature 1.10.11 §5): one decision-log
row (with the briefing's conversation_id, no nullable seam) and one access-audit row per briefing,
both metadata only."""

from unittest.mock import AsyncMock, patch

import pytest
from uuid6 import uuid7

from src.app.core.briefing.audit import record_briefing_audit
from src.app.core.llm.briefing import BRIEFING_PROMPT_VERSION

MODULE = "src.app.core.briefing.audit"


class TestRecordBriefingAudit:
    @pytest.mark.asyncio
    async def test_writes_one_decision_and_one_access_row(self, mock_db):
        user_id, conversation_id = uuid7(), uuid7()
        with (
            patch(f"{MODULE}.crud_ai_decision_logs") as mock_decision,
            patch(f"{MODULE}.crud_ai_access_audits") as mock_access,
        ):
            mock_decision.create = AsyncMock()
            mock_access.create = AsyncMock()
            await record_briefing_audit(mock_db, user_id, conversation_id, steps=2, verified=True)

        d = mock_decision.create.await_args.kwargs["object"]
        assert d.user_id == user_id and d.conversation_id == conversation_id
        assert d.prompt_version == BRIEFING_PROMPT_VERSION and d.steps == 2 and d.verified is True
        assert d.tools[0]["engine"] == "briefing"

        a = mock_access.create.await_args.kwargs["object"]
        assert a.actor == "briefing" and a.source_type == "briefing_inputs"
        assert a.source_id is None and a.purpose == "briefing_composition"

    @pytest.mark.asyncio
    async def test_quiet_day_records_zero_steps_unverified(self, mock_db):
        with (
            patch(f"{MODULE}.crud_ai_decision_logs") as mock_decision,
            patch(f"{MODULE}.crud_ai_access_audits") as mock_access,
        ):
            mock_decision.create = AsyncMock()
            mock_access.create = AsyncMock()
            await record_briefing_audit(mock_db, uuid7(), uuid7(), steps=0, verified=False)

        d = mock_decision.create.await_args.kwargs["object"]
        assert d.steps == 0 and d.verified is False
