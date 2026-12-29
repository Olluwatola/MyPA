"""1.19: answering a write confirmation (claim, expiry, bad options), failure after the claim, and
delete/restore matching."""

from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from uuid6 import uuid7

from src.app.core.llm import agent_tools, approvals
from src.app.core.llm.agent import AgentResult, AgentSuspended, ToolActionFailed, run_agent
from src.app.core.llm.approvals import answer_typed
from src.app.core.llm.provider import LlmCompletionResult, LlmUsage, ToolCall
from src.app.core.telegram import jobs


def _run(status: str = "awaiting_confirmation") -> dict:
    return {
        "id": uuid7(), "conversation_id": uuid7(), "status": status, "created_at": datetime.now(UTC),
        "state": {"remaining_calls": [{"name": "create_task", "arguments": {}}]},
    }


async def _answer(run, message=None, claimed=True, **answer):
    db, queue = AsyncMock(), AsyncMock()
    result = MagicMock()
    result.scalar_one_or_none.return_value = run["id"] if claimed else None
    db.execute = AsyncMock(return_value=result)
    with (
        patch.object(approvals, "crud_agent_runs") as runs,
        patch.object(approvals, "crud_messages") as messages,
        patch.object(approvals, "resolve_message", new=AsyncMock()),
        patch.object(approvals, "record_approval", new=AsyncMock()) as record,
        patch.object(approvals, "publish_message", new=AsyncMock()),
    ):
        runs.get = AsyncMock(return_value=run)
        messages.get_multi = AsyncMock(return_value={"data": [message] if message else []})
        messages.create = AsyncMock(return_value={"seq": 1})
        outcome = await approvals.answer_confirmation(
            db, uuid7(), run["id"], channel="in_app", queue=queue, **answer
        )
    return outcome, queue, record


def _question(options: list[str], age_hours: int = 0) -> dict:
    return {
        "id": uuid7(), "options": [{"id": o} for o in options],
        "created_at": datetime.now(UTC) - timedelta(hours=age_hours),
    }


class TestAnswerConfirmation:
    @pytest.mark.asyncio
    async def test_yes_claims_and_enqueues_once(self):
        outcome, queue, record = await _answer(_run(), _question(["y", "n", "a"]), option_id="y")
        assert outcome == "accepted"
        assert queue.enqueue_job.await_args.args[0] == "resume_agent_run"
        assert record.await_args.args[-1] == "approved"

    @pytest.mark.asyncio
    async def test_second_tap_loses_the_claim(self):
        outcome, queue, _ = await _answer(_run(), _question(["y", "n"]), claimed=False, option_id="y")
        assert outcome == "already_answered"
        queue.enqueue_job.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_older_than_a_day_expires_and_nothing_runs(self):
        outcome, queue, record = await _answer(_run(), _question(["y", "n"], age_hours=25), option_id="y")
        assert outcome == "expired"
        queue.enqueue_job.assert_not_awaited()
        assert record.await_args.args[-1] == "expired"

    @pytest.mark.asyncio
    async def test_always_is_refused_when_not_offered(self):
        outcome, queue, _ = await _answer(_run(), _question(["y", "n"]), option_id="a")
        assert outcome == "invalid"
        queue.enqueue_job.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_keep_them_all_wins_over_ticked_items(self):
        _, queue, _ = await _answer(_run(), _question(["1", "2", "0"]), option_ids=["1", "0"])
        assert queue.enqueue_job.await_args.args[-2:] == ("n", [])


@pytest.mark.asyncio
async def test_failure_after_the_claim_is_reported():
    run = _run("running")
    with (
        patch.object(jobs, "local_session") as session,
        patch.object(jobs, "crud_agent_runs") as runs,
        patch.object(jobs, "_resume_confirmed", new=AsyncMock(side_effect=RuntimeError("boom"))),
        patch.object(jobs, "_persist_and_send_outcome", new=AsyncMock()) as deliver,
    ):
        session.return_value.__aenter__.return_value = AsyncMock()
        runs.get = AsyncMock(return_value=run)
        await jobs.resume_agent_run({}, str(uuid7()), None, str(run["id"]), "y")
    assert deliver.await_args.args[-1].text == jobs.RESUME_FAILED_REPLY


def _items(*titles: str) -> dict:
    return {"data": [{"id": uuid7(), "title": title} for title in titles]}


async def _match(rows: dict, query: str = "gym"):
    with (
        patch.object(agent_tools, "crud_tasks") as tasks,
        patch.object(agent_tools, "crud_ai_access_audits") as audits,
    ):
        tasks.get_multi = AsyncMock(return_value=rows)
        audits.create = AsyncMock()
        prepared = await agent_tools._match_for_change(
            AsyncMock(), uuid7(), {"item_type": "task", "query": query}, restore=False
        )
    assert audits.create.await_count == len(prepared.ids)
    return prepared


class TestDeleteMatching:
    @pytest.mark.asyncio
    async def test_one_match_names_it(self):
        prepared = await _match(_items("Go to gym", "Buy milk"))
        assert prepared.label == "Delete task “Go to gym”?"

    @pytest.mark.asyncio
    async def test_several_matches_are_listed(self):
        prepared = await _match(_items("Gym shoes", "Gym fees"))
        assert prepared.titles == ["Gym shoes", "Gym fees"]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("rows", [_items("Buy milk"), _items(*[f"gym {n}" for n in range(10)])])
    async def test_none_or_too_many_fails(self, rows):
        with pytest.raises(ToolActionFailed):
            await _match(rows)


@pytest.mark.asyncio
async def test_delete_asks_even_when_granted_and_binds_the_ids():
    call = ToolCall(id="c1", name="delete_items", arguments={"item_type": "task", "query": "gym", "ids": ["forged"]})
    completion = LlmCompletionResult(
        text="", tool_calls=[call], stop_reason="tool_use", model="m", provider="p",
        usage=LlmUsage(prompt_tokens=1, completion_tokens=1),
    )
    llm = MagicMock()
    llm.complete = AsyncMock(return_value=completion)
    rows = _items("Go to gym")
    with (
        patch("src.app.core.llm.agent.service.llm_service", llm),
        patch.object(agent_tools, "crud_tasks") as tasks,
        patch.object(agent_tools, "crud_ai_access_audits") as audits,
    ):
        tasks.get_multi = AsyncMock(return_value=rows)
        audits.create = AsyncMock()
        outcome = await run_agent(
            AsyncMock(), uuid7(), [], agent_tools.AGENT_TOOLS, grants=frozenset({"delete_items"})
        )
    assert isinstance(outcome, AgentSuspended) and not isinstance(outcome, AgentResult)
    assert outcome.allow_always is False
    assert outcome.state["remaining_calls"][0]["arguments"]["ids"] == [str(rows["data"][0]["id"])]


@pytest.mark.asyncio
async def test_delete_and_restore_act_only_on_the_saved_ids():
    item_id = uuid7()
    args = {"item_type": "task", "ids": [str(item_id)]}
    for handler, change in ((agent_tools._delete_items, "delete_item"), (agent_tools._restore_item, "undelete_item")):
        with (
            patch.object(agent_tools, "crud_tasks") as tasks,
            patch.object(agent_tools, change, new=AsyncMock()) as act,
        ):
            tasks.get = AsyncMock(return_value={"id": item_id, "title": "Go to gym"})
            text = await handler(AsyncMock(), uuid7(), args)
        assert "Go to gym" in text
        assert act.await_args.args[2] == item_id


class TestAnswerTyped:
    async def _typed(self, text: str, tool: str = "create_task", arguments: dict | None = None) -> tuple[bool, object]:
        message = {"type": "task_confirmation", "resolved_at": None, "agent_run_id": uuid7(),
                   "options": [{"id": "y"}, {"id": "n"}]}
        run = {"id": uuid7(), "state": {"remaining_calls": [{"name": tool, "arguments": arguments or {}}]}}
        with (
            patch(
                "src.app.core.llm.approvals.crud_messages.get_multi",
                new=AsyncMock(return_value={"data": [message]}),
            ),
            patch("src.app.core.llm.approvals.crud_agent_runs.get", new=AsyncMock(return_value=run)),
            patch("src.app.core.llm.approvals.answer_confirmation", new=AsyncMock(return_value="accepted")) as answer,
        ):
            handled = await answer_typed(AsyncMock(), uuid7(), uuid7(), text, channel="in_app", queue=AsyncMock())
        return handled, answer

    @pytest.mark.asyncio
    async def test_a_clear_yes_answers_the_open_question(self):
        handled, answer = await self._typed("Yes!")
        assert handled is True
        assert answer.await_args.kwargs["option_id"] == "y" and answer.await_args.kwargs["typed"] is True

    @pytest.mark.asyncio
    async def test_yes_with_more_words_is_an_ordinary_message(self):
        handled, answer = await self._typed("yes, but Friday")
        assert handled is False
        answer.assert_not_awaited()

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("tool", "arguments"), [("delete_items", {}), ("move_event", {"guests": ["a@b.test"]})]
    )
    async def test_delete_and_guest_changes_need_a_tap(self, tool, arguments):
        handled, answer = await self._typed("yes", tool, arguments)
        assert handled is False
        answer.assert_not_awaited()
