"""Unit tests for core/llm/agent.py: the ReAct loop dispatches tool calls to handlers,
feeds observations (and handler errors) back, records the calls made, and falls back to a
final no-tools call when the step budget is exhausted."""

from unittest.mock import ANY, AsyncMock, MagicMock, patch
from uuid import uuid4

import pytest

from src.app.core.llm.agent import AgentResult, AgentSuspended, Tool, ToolActionFailed, resume_agent, run_agent
from src.app.core.llm.provider import LlmCompletionResult, LlmMessage, LlmUsage, ToolCall, ToolDefinition

MODULE = "src.app.core.llm.agent"


def _tool(handler) -> Tool:
    definition = ToolDefinition(name="search_tasks", description="d", parameters={"type": "object", "properties": {}})
    return Tool(definition=definition, handler=handler)


def _write_tool(handler, name: str = "create_task") -> Tool:
    definition = ToolDefinition(name=name, description="d", parameters={"type": "object", "properties": {}})
    return Tool(
        definition=definition, handler=handler, writes=True, always_allowed=True,
        confirm_label=lambda a: f"Create {a.get('title')}?",
    )


def _tool_use(calls: list[ToolCall]) -> LlmCompletionResult:
    return LlmCompletionResult(
        text="thinking",
        model="m",
        provider="p",
        usage=LlmUsage(prompt_tokens=1, completion_tokens=1),
        tool_calls=calls,
        stop_reason="tool_use",
    )


def _final(text: str) -> LlmCompletionResult:
    return LlmCompletionResult(text=text, model="m", provider="p", usage=LlmUsage(prompt_tokens=1, completion_tokens=1))


def _service(side_effect) -> MagicMock:
    svc = MagicMock()
    svc.complete = AsyncMock(side_effect=side_effect)
    return svc


class TestRunAgent:
    @pytest.mark.asyncio
    async def test_tool_call_dispatched_and_observation_fed_back(self, mock_db):
        user_id = uuid4()
        handler = AsyncMock(return_value="found 3 tasks")
        calls = [ToolCall(id="c1", name="search_tasks", arguments={"status": "open"})]
        svc = _service([_tool_use(calls), _final("you have 3 tasks")])

        with patch(f"{MODULE}.service.llm_service", svc):
            msgs = [LlmMessage(role="user", content="how many tasks?")]
            result = await run_agent(mock_db, user_id, msgs, [_tool(handler)])

        assert result.text == "you have 3 tasks"
        assert result.tool_calls == [("search_tasks", {"status": "open"})]
        handler.assert_awaited_once_with(mock_db, user_id, {"status": "open"})

        first_kwargs = svc.complete.call_args_list[0].kwargs
        assert [t.name for t in first_kwargs["tools"]] == ["search_tasks"]
        assert first_kwargs["tool_choice"] == "auto"

        second_msgs = svc.complete.call_args_list[1].kwargs["messages"]
        assert any(m.role == "assistant" and m.tool_calls for m in second_msgs)
        assert any(m.role == "tool" and m.content == "found 3 tasks" for m in second_msgs)

    @pytest.mark.asyncio
    async def test_unknown_tool_feeds_error_without_calling_handler(self, mock_db):
        handler = AsyncMock(return_value="unused")
        calls = [ToolCall(id="c1", name="does_not_exist", arguments={})]
        svc = _service([_tool_use(calls), _final("sorry, I can't")])

        with patch(f"{MODULE}.service.llm_service", svc):
            result = await run_agent(mock_db, uuid4(), [LlmMessage(role="user", content="hi")], [_tool(handler)])

        handler.assert_not_awaited()
        assert result.text == "sorry, I can't"
        second_msgs = svc.complete.call_args_list[1].kwargs["messages"]
        assert any(m.role == "tool" and "unknown tool" in m.content for m in second_msgs)

    @pytest.mark.asyncio
    async def test_handler_error_is_fed_back_so_the_loop_recovers(self, mock_db):
        handler = AsyncMock(side_effect=RuntimeError("boom"))
        calls = [ToolCall(id="c1", name="search_tasks", arguments={})]
        svc = _service([_tool_use(calls), _final("recovered")])

        with patch(f"{MODULE}.service.llm_service", svc):
            result = await run_agent(mock_db, uuid4(), [LlmMessage(role="user", content="hi")], [_tool(handler)])

        assert result.text == "recovered"
        second_msgs = svc.complete.call_args_list[1].kwargs["messages"]
        assert any(m.role == "tool" and "Error running 'search_tasks': boom" in m.content for m in second_msgs)

    @pytest.mark.asyncio
    async def test_step_budget_exhausted_falls_back_to_a_final_no_tools_call(self, mock_db):
        handler = AsyncMock(return_value="obs")
        calls = [ToolCall(id="c1", name="search_tasks", arguments={})]
        svc = _service([_tool_use(calls), _final("final answer")])

        with patch(f"{MODULE}.service.llm_service", svc):
            result = await run_agent(
                mock_db, uuid4(), [LlmMessage(role="user", content="hi")], [_tool(handler)], max_steps=1
            )

        assert result.steps == 1
        assert result.text == "final answer"
        handler.assert_awaited_once()
        # The final recovery call must not offer tools, forcing a plain-text answer.
        assert svc.complete.call_args_list[1].kwargs.get("tools") is None

    @pytest.mark.asyncio
    async def test_plain_text_answer_makes_no_tool_calls(self, mock_db):
        svc = _service([_final("just chatting")])

        with patch(f"{MODULE}.service.llm_service", svc):
            result = await run_agent(mock_db, uuid4(), [LlmMessage(role="user", content="hi")], [_tool(AsyncMock())])

        assert result.text == "just chatting"
        assert result.tool_calls == []
        assert svc.complete.call_count == 1


class TestWriteConfirmGuardrail:
    @pytest.mark.asyncio
    async def test_ungranted_write_suspends_without_running_the_handler(self, mock_db):
        handler = AsyncMock(return_value="created")
        calls = [ToolCall(id="w1", name="create_task", arguments={"title": "Milk"})]
        svc = _service([_tool_use(calls)])  # suspends before any further model call

        msgs = [LlmMessage(role="user", content="add milk")]
        with patch(f"{MODULE}.service.llm_service", svc):
            out = await run_agent(mock_db, uuid4(), msgs, [_write_tool(handler)])

        assert isinstance(out, AgentSuspended)
        assert out.tool_name == "create_task"
        assert out.label == "Create Milk?"
        assert out.state["remaining_calls"][0]["name"] == "create_task"
        handler.assert_not_awaited()
        assert svc.complete.call_count == 1

    @pytest.mark.asyncio
    async def test_granted_write_runs_inline(self, mock_db):
        handler = AsyncMock(return_value="created task Milk")
        calls = [ToolCall(id="w1", name="create_task", arguments={"title": "Milk"})]
        svc = _service([_tool_use(calls), _final("done, added milk")])

        with patch(f"{MODULE}.service.llm_service", svc):
            out = await run_agent(
                mock_db, uuid4(), [LlmMessage(role="user", content="add milk")], [_write_tool(handler)],
                grants=frozenset({"create_task"}),
            )

        assert isinstance(out, AgentResult)
        assert out.text == "done, added milk"
        handler.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_resume_run_executes_the_pending_write_then_continues(self, mock_db):
        handler = AsyncMock(return_value="created task Milk")
        calls = [ToolCall(id="w1", name="create_task", arguments={"title": "Milk"})]
        svc = _service([_tool_use(calls), _final("all set")])
        tool = _write_tool(handler)

        with patch(f"{MODULE}.service.llm_service", svc):
            suspended = await run_agent(mock_db, uuid4(), [LlmMessage(role="user", content="add milk")], [tool])
            assert isinstance(suspended, AgentSuspended)
            result = await resume_agent(mock_db, uuid4(), suspended.state, [tool], decision="run")

        assert isinstance(result, AgentResult)
        assert result.text == "all set"
        handler.assert_awaited_once_with(mock_db, ANY, {"title": "Milk"})
        final_msgs = svc.complete.call_args_list[-1].kwargs["messages"]
        assert any(m.role == "tool" and m.content == "created task Milk" for m in final_msgs)

    @pytest.mark.asyncio
    async def test_resume_skip_feeds_a_declined_observation(self, mock_db):
        handler = AsyncMock(return_value="created")
        calls = [ToolCall(id="w1", name="create_task", arguments={"title": "Milk"})]
        svc = _service([_tool_use(calls), _final("okay, left it")])
        tool = _write_tool(handler)

        with patch(f"{MODULE}.service.llm_service", svc):
            suspended = await run_agent(mock_db, uuid4(), [LlmMessage(role="user", content="add milk")], [tool])
            result = await resume_agent(mock_db, uuid4(), suspended.state, [tool], decision="skip")

        assert isinstance(result, AgentResult)
        handler.assert_not_awaited()
        final_msgs = svc.complete.call_args_list[-1].kwargs["messages"]
        assert any(m.role == "tool" and "declined to run 'create_task'" in m.content for m in final_msgs)


def _ask_tool() -> Tool:
    definition = ToolDefinition(name="ask_user", description="d", parameters={"type": "object", "properties": {}})
    return Tool(definition=definition, handler=AsyncMock(side_effect=AssertionError("never run")), interrupts=True)


class TestAskInterrupt:
    @pytest.mark.asyncio
    async def test_ask_tool_suspends_and_caps_options_without_running_the_handler(self, mock_db):
        calls = [
            ToolCall(
                id="a1",
                name="ask_user",
                arguments={"question": "Which one?", "options": ["A", "B", "C", "D"], "multiselect": False},
            )
        ]
        svc = _service([_tool_use(calls)])
        tool = _ask_tool()

        with patch(f"{MODULE}.service.llm_service", svc):
            out = await run_agent(mock_db, uuid4(), [LlmMessage(role="user", content="?")], [tool])

        assert isinstance(out, AgentSuspended)
        assert out.kind == "ask"
        assert out.question == "Which one?"
        assert out.options == ["A", "B", "C"]  # capped to 3 for single-answer
        assert out.multiselect is False
        tool.handler.assert_not_awaited()
        assert svc.complete.call_count == 1

    @pytest.mark.asyncio
    async def test_resume_feeds_a_single_answer_as_the_observation(self, mock_db):
        calls = [ToolCall(id="a1", name="ask_user", arguments={"question": "Which?", "options": ["A", "B"]})]
        svc = _service([_tool_use(calls), _final("Okay, going with A.")])
        tool = _ask_tool()

        with patch(f"{MODULE}.service.llm_service", svc):
            suspended = await run_agent(mock_db, uuid4(), [LlmMessage(role="user", content="?")], [tool])
            assert isinstance(suspended, AgentSuspended)
            result = await resume_agent(mock_db, uuid4(), suspended.state, [tool], answer="A")

        assert isinstance(result, AgentResult)
        assert result.text == "Okay, going with A."
        assert result.tool_outcomes == [("ask_user", True)]
        final_msgs = svc.complete.call_args_list[-1].kwargs["messages"]
        assert any(m.role == "tool" and m.content == "A" for m in final_msgs)

    @pytest.mark.asyncio
    async def test_resume_feeds_a_multi_answer_list_as_the_observation(self, mock_db):
        args = {"question": "Which?", "options": ["A", "B"], "multiselect": True}
        calls = [ToolCall(id="a1", name="ask_user", arguments=args)]
        svc = _service([_tool_use(calls), _final("Noted A and B.")])
        tool = _ask_tool()

        with patch(f"{MODULE}.service.llm_service", svc):
            suspended = await run_agent(mock_db, uuid4(), [LlmMessage(role="user", content="?")], [tool])
            result = await resume_agent(mock_db, uuid4(), suspended.state, [tool], answer=["A", "B"])

        assert isinstance(result, AgentResult)
        final_msgs = svc.complete.call_args_list[-1].kwargs["messages"]
        assert any(m.role == "tool" and m.content == "A; B" for m in final_msgs)


class TestVerifyBeforeClaim:
    @pytest.mark.asyncio
    async def test_a_failed_write_forces_a_verification_reflection_pass(self, mock_db):
        # The write handler reports the action didn't happen; the draft reply then goes through
        # one honesty-reflection pass with the failure noted.
        handler = AsyncMock(side_effect=ToolActionFailed("No open task matches “milk”."))
        calls = [ToolCall(id="w1", name="create_task", arguments={"title": "Milk"})]
        svc = _service([_tool_use(calls), _final("All done, created it!"), _final("I couldn't find that task.")])

        with patch(f"{MODULE}.service.llm_service", svc):
            result = await run_agent(
                mock_db, uuid4(), [LlmMessage(role="user", content="add milk")], [_write_tool(handler)],
                grants=frozenset({"create_task"}),  # granted so it runs inline and fails
            )

        assert isinstance(result, AgentResult)
        assert result.verified is True
        assert result.text == "I couldn't find that task."
        assert result.tool_outcomes == [("create_task", False)]  # recorded for the decision log
        assert svc.complete.call_count == 3
        verify_msgs = svc.complete.call_args_list[-1].kwargs["messages"]
        assert any(m.role == "assistant" and m.content == "All done, created it!" for m in verify_msgs)
        assert any(m.role == "system" and "did NOT succeed" in (m.content or "") for m in verify_msgs)

    @pytest.mark.asyncio
    async def test_a_successful_write_skips_verification(self, mock_db):
        handler = AsyncMock(return_value="Created task “Milk”.")
        calls = [ToolCall(id="w1", name="create_task", arguments={"title": "Milk"})]
        svc = _service([_tool_use(calls), _final("Done — added milk.")])

        with patch(f"{MODULE}.service.llm_service", svc):
            result = await run_agent(
                mock_db, uuid4(), [LlmMessage(role="user", content="add milk")], [_write_tool(handler)],
                grants=frozenset({"create_task"}),
            )

        assert isinstance(result, AgentResult)
        assert result.verified is False
        assert result.text == "Done — added milk."
        assert result.tool_outcomes == [("create_task", True)]
        assert svc.complete.call_count == 2

    @pytest.mark.asyncio
    async def test_resume_run_that_fails_also_verifies(self, mock_db):
        handler = AsyncMock(side_effect=ToolActionFailed("No open task matches “milk”."))
        calls = [ToolCall(id="w1", name="create_task", arguments={"title": "Milk"})]
        svc = _service([_tool_use(calls), _final("Created it!"), _final("Actually, I couldn't.")])
        tool = _write_tool(handler)

        with patch(f"{MODULE}.service.llm_service", svc):
            suspended = await run_agent(mock_db, uuid4(), [LlmMessage(role="user", content="add milk")], [tool])
            assert isinstance(suspended, AgentSuspended)
            result = await resume_agent(mock_db, uuid4(), suspended.state, [tool], decision="run")

        assert isinstance(result, AgentResult)
        assert result.verified is True
        assert result.text == "Actually, I couldn't."
        # The failed action isn't offered again, so it can't ask for a second approval.
        offered = [t.name for t in svc.complete.call_args_list[1].kwargs["tools"]]
        assert "create_task" not in offered
