"""Unit tests for core/memory/extraction_jobs.py (Feature 1.10.8): the batch conversation
extraction reads only the user `text` turns past the watermark, runs the pipeline **once** over
their concatenation, advances `extracted_through_seq`, and writes one metadata-only `ai_decision_log`
+ `ai_access_audit` row per run; the cadence gate decides whether a firing job extracts now (idle /
cap) or re-defers; and the crash-backstop cron re-enqueues stale ones."""

from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from uuid6 import uuid7

from src.app.core.llm.extraction import ExtractionOutcome
from src.app.core.llm.service import BudgetExceededError
from src.app.core.memory import extraction_jobs
from src.app.core.memory.extraction_jobs import run_conversation_extraction, sweep_stale_conversation_extractions

MODULE = "src.app.core.memory.extraction_jobs"
NOW = datetime(2026, 11, 30, 12, 0, tzinfo=UTC)
OUTCOME = ExtractionOutcome(records=[{"id": uuid7()}], tasks=1)


class _FakeSessionCM:
    def __init__(self, db):
        self._db = db

    async def __aenter__(self):
        return self._db

    async def __aexit__(self, *exc_info):
        return False


def _conversation(user_id, *, kind="user_started", extracted_through_seq=None, idle_seconds=600):
    """`idle_seconds` back from NOW is the last activity — default 10 min (past the 5-min idle
    window, so by default a firing job extracts)."""
    return {
        "id": uuid7(),
        "user_id": user_id,
        "kind": kind,
        "title": "Today",
        "extracted_through_seq": extracted_through_seq,
        "last_activity_at": NOW - timedelta(seconds=idle_seconds),
    }


def _turn(seq, content, channel="telegram", age_seconds=60, role="user"):
    created_at = NOW - timedelta(seconds=age_seconds)
    turn = {"id": uuid7(), "seq": seq, "content": content, "channel": channel, "created_at": created_at}
    return {**turn, "role": role}


@contextmanager
def _patched(conversation, turns, context=()):
    """Patch every collaborator of the job and yield a namespace of the mocks."""
    with (
        patch(f"{MODULE}.local_session", new=lambda: _FakeSessionCM(AsyncMock())),
        patch(f"{MODULE}.crud_conversations") as conv,
        patch(f"{MODULE}.crud_messages") as msgs,
        patch(f"{MODULE}.run_memory_extraction_pipeline", new=AsyncMock(return_value=OUTCOME)) as pipeline,
        patch(f"{MODULE}.crud_ai_decision_logs") as decision,
        patch(f"{MODULE}.crud_ai_access_audits") as access,
        patch(f"{MODULE}.datetime") as dt,
        patch(f"{MODULE}.crud_users.get", new=AsyncMock(return_value={"timezone": "UTC"})),
    ):
        dt.now.return_value = NOW
        conv.get = AsyncMock(return_value=conversation)
        conv.update = AsyncMock()
        # context is asked for newest first, the new turns oldest first
        msgs.get_multi = AsyncMock(
            side_effect=lambda **kw: {"data": list(context)[::-1] if "seq__lte" in kw else turns}
        )
        decision.create = AsyncMock()
        access.create = AsyncMock()
        yield SimpleNamespace(conv=conv, msgs=msgs, pipeline=pipeline, decision=decision, access=access)


class TestRunConversationExtraction:
    @pytest.mark.asyncio
    async def test_batch_extracts_since_watermark_in_one_call_and_advances(self):
        user_id = uuid7()
        conversation = _conversation(user_id, extracted_through_seq=5)
        turns = [_turn(6, "buy milk"), _turn(7, "call the dentist"), _turn(8, "email Sam")]

        with _patched(conversation, turns) as m:
            await run_conversation_extraction({}, str(conversation["id"]))

        m.pipeline.assert_awaited_once()
        kwargs = m.pipeline.await_args.kwargs
        origin = kwargs["origin"]  # 1.17: the conversation + its last extracted turn
        assert origin.kind == "conversation" and origin.ref == str(conversation["id"])
        assert origin.label == "Today" and origin.message_id == turns[-1]["id"]
        assert origin.url == f"/chat?c={conversation['id']}"
        assert kwargs["user_id"] == user_id
        assert kwargs["source_type"] == "conversation"
        assert kwargs["content"] == extraction_jobs.format_chat_input([], turns)
        assert m.conv.update.await_args.kwargs["object"] == {"extracted_through_seq": 8}

        get_kwargs = m.msgs.get_multi.await_args_list[0].kwargs
        assert get_kwargs["role__in"] == ["user", "assistant"] and get_kwargs["type"] == "text"
        assert get_kwargs["seq__gt"] == 5

    @pytest.mark.asyncio
    async def test_writes_decision_log_and_access_audit_rows(self):
        user_id = uuid7()
        conversation = _conversation(user_id, extracted_through_seq=5)
        turns = [_turn(6, "a"), _turn(7, "b")]

        with _patched(conversation, turns) as m:
            await run_conversation_extraction({}, str(conversation["id"]))

        decision_obj = m.decision.create.await_args.kwargs["object"]
        assert decision_obj.user_id == user_id and decision_obj.conversation_id == conversation["id"]
        assert decision_obj.prompt_version == extraction_jobs.EXTRACTION_PROMPT_VERSION
        assert decision_obj.tools[0]["engine"] == "extraction" and decision_obj.tools[0]["turns"] == 2

        access_obj = m.access.create.await_args.kwargs["object"]
        assert access_obj.user_id == user_id
        assert access_obj.actor == "extraction"
        assert access_obj.source_type == "conversation" and access_obj.source_id == conversation["id"]
        assert access_obj.purpose == "memory_extraction"

    @pytest.mark.asyncio
    async def test_no_watermark_loads_all_user_turns(self):
        conversation = _conversation(uuid7(), extracted_through_seq=None)
        with _patched(conversation, [_turn(1, "hi")]) as m:
            await run_conversation_extraction({}, str(conversation["id"]))
        assert "seq__gt" not in m.msgs.get_multi.await_args.kwargs

    @pytest.mark.asyncio
    async def test_no_new_turns_does_not_extract_or_advance_or_audit(self):
        conversation = _conversation(uuid7(), extracted_through_seq=5)
        with _patched(conversation, []) as m:
            await run_conversation_extraction({}, str(conversation["id"]))
        m.pipeline.assert_not_awaited()
        m.conv.update.assert_not_awaited()
        m.decision.create.assert_not_awaited()
        m.access.create.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_clarification_conversation_is_never_extracted(self):
        conversation = _conversation(uuid7(), kind="clarification")
        with _patched(conversation, []) as m:
            await run_conversation_extraction({}, str(conversation["id"]))
        m.msgs.get_multi.assert_not_awaited()
        m.pipeline.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_missing_conversation_is_a_noop(self):
        with _patched(None, []) as m:
            await run_conversation_extraction({}, str(uuid7()))
        m.pipeline.assert_not_awaited()


class TestChatPass:
    @pytest.mark.asyncio
    async def test_covered_turns_are_context_and_assistant_turns_are_included(self):
        conversation = _conversation(uuid7(), extracted_through_seq=2)
        context = [_turn(1, "send Ada the invoice"), _turn(2, "Add it as a task?", role="assistant")]
        turns = [_turn(3, "yes, do that"), _turn(4, "Done.", role="assistant")]
        with _patched(conversation, turns, context) as m:
            await run_conversation_extraction({}, str(conversation["id"]))

        content = m.pipeline.await_args.kwargs["content"]
        old, new = content.split("New turns")
        assert "send Ada the invoice" in old and "assistant: Add it as a task?" in old
        assert "user: yes, do that" in new and "assistant: Done." in new
        assert m.pipeline.await_args.kwargs["origin"].message_id == turns[0]["id"]  # the user's turn
        assert m.conv.update.await_args.kwargs["object"] == {"extracted_through_seq": 4}

    @pytest.mark.asyncio
    async def test_over_budget_advances_only_over_the_turns_sent(self):
        conversation = _conversation(uuid7())
        turns = [_turn(1, "a" * 100), _turn(2, "b" * 100), _turn(3, "c" * 100)]
        with (
            _patched(conversation, turns) as m,
            patch.object(extraction_jobs.settings, "EXTRACTION_MAX_INPUT_CHARS", 400),
        ):
            await run_conversation_extraction({}, str(conversation["id"]))

        content = m.pipeline.await_args.kwargs["content"]
        assert "b" * 100 in content and "c" not in content.split("user:", 1)[1]
        assert m.conv.update.await_args.kwargs["object"] == {"extracted_through_seq": 2}

    def test_one_oversized_turn_is_cut_to_its_end(self):
        with patch.object(extraction_jobs.settings, "EXTRACTION_MAX_INPUT_CHARS", 120):
            content, batch = extraction_jobs._fit_batch([_turn(1, "old " * 50)], [_turn(2, "x" * 500 + "TAIL")])
        assert len(content) == 120 and content.endswith("TAIL") and len(batch) == 1

    @pytest.mark.asyncio
    async def test_daily_cap_holds_the_watermark_without_raising(self):
        conversation = _conversation(uuid7())
        with _patched(conversation, [_turn(1, "a")]) as m:
            m.pipeline.side_effect = BudgetExceededError("cap")
            await run_conversation_extraction({}, str(conversation["id"]))
        m.conv.update.assert_not_awaited()
        m.decision.create.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_a_failed_call_holds_the_watermark(self):
        conversation = _conversation(uuid7())
        with _patched(conversation, [_turn(1, "a")]) as m:
            m.pipeline.side_effect = RuntimeError("provider down")
            with pytest.raises(RuntimeError):
                await run_conversation_extraction({}, str(conversation["id"]))
        m.conv.update.assert_not_awaited()


class TestCadenceGate:
    async def _run(self, conversation, turns):
        ctx = {"redis": AsyncMock()}
        with _patched(conversation, turns) as m:
            await run_conversation_extraction(ctx, str(conversation["id"]))
        return ctx, m.pipeline

    @pytest.mark.asyncio
    async def test_still_active_under_cap_redefers_without_extracting(self):
        conversation = _conversation(uuid7(), idle_seconds=60)  # 1 min ago (< 5-min idle)
        turns = [_turn(1, "a", age_seconds=90), _turn(2, "b", age_seconds=60)]
        ctx, pipeline = await self._run(conversation, turns)

        pipeline.assert_not_awaited()
        ctx["redis"].enqueue_job.assert_awaited_once()
        call = ctx["redis"].enqueue_job.await_args
        assert call.args[0] == "run_conversation_extraction"
        # Re-deferred under the last-activity-keyed wait id, not the base id, and for the remaining window.
        assert call.kwargs["_job_id"] == extraction_jobs._redefer_job_id(conversation)
        assert call.kwargs["_job_id"] != extraction_jobs.extraction_job_id(conversation["id"])
        assert call.kwargs["_defer_by"] == pytest.approx(240.0)  # 300 - 60

    @pytest.mark.asyncio
    async def test_idle_window_elapsed_extracts(self):
        conversation = _conversation(uuid7(), idle_seconds=600)  # 10 min quiet
        _, pipeline = await self._run(conversation, [_turn(1, "a", age_seconds=600)])
        pipeline.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_message_cap_forces_extraction_while_active(self):
        from src.app.core.config import settings

        conversation = _conversation(uuid7(), idle_seconds=10)  # very active
        turns = [_turn(i, "x", age_seconds=30) for i in range(1, settings.CHAT_EXTRACTION_MAX_MESSAGES + 1)]
        _, pipeline = await self._run(conversation, turns)
        pipeline.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_session_age_forces_extraction_while_active(self):
        conversation = _conversation(uuid7(), idle_seconds=10)  # active
        turns = [_turn(1, "old", age_seconds=4000), _turn(2, "new", age_seconds=10)]  # oldest past 1h window
        _, pipeline = await self._run(conversation, turns)
        pipeline.assert_awaited_once()


class TestSweepBackstop:
    @pytest.mark.asyncio
    async def test_enqueues_each_stale_conversation_under_the_base_id(self):
        cid1, cid2 = uuid7(), uuid7()
        ctx = {"redis": AsyncMock()}
        with (
            patch(f"{MODULE}.local_session", new=lambda: _FakeSessionCM(AsyncMock())),
            patch(f"{MODULE}._conversations_needing_extraction", new=AsyncMock(return_value=[cid1, cid2])),
        ):
            await sweep_stale_conversation_extractions(ctx)

        assert ctx["redis"].enqueue_job.await_count == 2
        ctx["redis"].enqueue_job.assert_any_call("run_conversation_extraction", str(cid1), _job_id=f"extract:{cid1}")
        ctx["redis"].enqueue_job.assert_any_call("run_conversation_extraction", str(cid2), _job_id=f"extract:{cid2}")

    @pytest.mark.asyncio
    async def test_no_stale_conversations_enqueues_nothing(self):
        ctx = {"redis": AsyncMock()}
        with (
            patch(f"{MODULE}.local_session", new=lambda: _FakeSessionCM(AsyncMock())),
            patch(f"{MODULE}._conversations_needing_extraction", new=AsyncMock(return_value=[])),
        ):
            await sweep_stale_conversation_extractions(ctx)
        ctx["redis"].enqueue_job.assert_not_awaited()


def test_job_ids_are_deterministic_and_distinct():
    cid = uuid7()
    conversation = {"id": cid, "last_activity_at": NOW}
    assert extraction_jobs.extraction_job_id(cid) == f"extract:{cid}"
    assert extraction_jobs._redefer_job_id(conversation) == f"extract:{cid}:wait:{int(NOW.timestamp())}"
    assert extraction_jobs._redefer_job_id(conversation) != extraction_jobs.extraction_job_id(cid)
