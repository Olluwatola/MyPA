"""The agent's calendar tools (1.20): always asked, addresses never made up, the shown event is the one
changed, and outside text is masked on the way to the model."""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from uuid6 import uuid7

from src.app.core.llm import agent
from src.app.core.llm import agent_calendar_tools as cal
from src.app.core.llm.agent import AgentSuspended, Tool, ToolActionFailed
from src.app.core.llm.agent_tools import AGENT_TOOLS
from src.app.core.llm.provider import LlmCompletionResult, LlmMessage, LlmUsage, ToolCall, ToolDefinition
from src.app.core.llm.transcript import run_transcript

SCOPED = {"scopes": "https://www.googleapis.com/auth/calendar.events"}
EVENT = {
    "id": "google-event-1",
    "summary": "Lunch with Ada",
    "start": {"dateTime": "2027-01-01T13:00:00+00:00"},
    "end": {"dateTime": "2027-01-01T14:00:00+00:00"},
    "attendees": [{"email": "me@x.com", "self": True}, {"email": "ada@x.com"}],
}


@pytest.fixture(autouse=True)
def google():
    with (
        patch.object(cal.crud_integration_connections, "get", new=AsyncMock(return_value=SCOPED)) as conn,
        patch.object(cal.crud_users, "get", new=AsyncMock(return_value={"timezone": "UTC"})),
        patch.object(cal, "get_valid_access_token", new=AsyncMock(return_value="tok")),
        patch.object(cal, "calendar_list_events", new=AsyncMock(return_value=[EVENT])),
        patch.object(cal.crud_ai_access_audits, "create", new=AsyncMock()) as audit,
    ):
        yield {"connection": conn, "audit": audit}


def said(text: str) -> None:
    run_transcript.set([LlmMessage(role="user", content=text)])


class TestGuests:
    @pytest.mark.asyncio
    async def test_an_address_the_user_gave_is_accepted_and_named_in_the_question(self, mock_db):
        said("lunch with ada@x.com on new year's day at 1")
        prepared = await cal._prepare_create(
            mock_db, uuid7(), {"title": "Lunch", "start": "2027-01-01T13:00", "guests": ["Ada@x.com"]}
        )
        assert "Google will email: ada@x.com" in prepared.label
        assert prepared.arguments["guests"] == ["ada@x.com"]
        assert prepared.arguments["end"].startswith("2027-01-01T14:00")

    @pytest.mark.asyncio
    async def test_an_address_nobody_gave_is_refused(self, mock_db):
        said("lunch with Ada")
        with pytest.raises(ToolActionFailed):
            await cal._prepare_create(
                mock_db, uuid7(), {"title": "Lunch", "start": "2027-01-01T13:00", "guests": ["ada@x.com"]}
            )

    def test_an_address_in_the_assistants_own_words_does_not_count(self):
        run_transcript.set([LlmMessage(role="assistant", content="shall I invite eve@x.com?")])
        assert cal.known_addresses() == set()


class TestChangeEvents:
    @pytest.mark.asyncio
    async def test_the_question_shows_the_event_and_binds_its_id_and_guests(self, mock_db, google):
        prepared = await cal._prepare_move(
            mock_db, uuid7(), {"event": "lunch", "new_start": "2027-01-02T13:00", "guests": []}
        )
        assert prepared.ids == ["google-event-1"]
        assert prepared.arguments["guests"] == ["ada@x.com"]  # the event's, whatever the model sent
        assert "Lunch with Ada" in prepared.label and "ada@x.com" in prepared.label
        assert google["audit"].await_count == 1

    @pytest.mark.asyncio
    async def test_the_reference_from_find_events_works(self, mock_db):
        prepared = await cal._prepare_cancel(mock_db, uuid7(), {"event": cal.event_ref("google-event-1")})
        assert prepared.ids == ["google-event-1"]

    @pytest.mark.asyncio
    async def test_without_the_permission_nothing_is_asked(self, mock_db, google):
        google["connection"].return_value = {"scopes": "https://www.googleapis.com/auth/calendar.readonly"}
        with pytest.raises(ToolActionFailed, match="reconnect Google"):
            await cal._prepare_cancel(mock_db, uuid7(), {"event": "lunch"})

    def test_calendar_changes_never_offer_always(self):
        tools = {t.definition.name: t for t in AGENT_TOOLS}
        for name in ("create_event", "move_event", "cancel_event"):
            assert tools[name].writes and tools[name].prepare and not tools[name].always_allowed


def _reply(text: str = "", calls: list[ToolCall] | None = None) -> LlmCompletionResult:
    return LlmCompletionResult(
        text=text, model="m", provider="p", usage=LlmUsage(prompt_tokens=1, completion_tokens=1), tool_calls=calls,
        stop_reason="tool_use" if calls else "end_turn",
    )


class TestMasking:
    @pytest.mark.asyncio
    async def test_outside_text_is_hidden_from_the_model_and_restored_in_what_it_returns(self, mock_db):
        read = Tool(
            definition=ToolDefinition(name="read_email", description="d", parameters={"type": "object"}),
            handler=AsyncMock(return_value="From: ada@x.com"), outside=True,
        )
        write = Tool(
            definition=ToolDefinition(name="send", description="d", parameters={"type": "object"}),
            handler=AsyncMock(), writes=True,
        )
        llm = MagicMock()
        llm.complete = AsyncMock(
            side_effect=[
                _reply(calls=[ToolCall(id="1", name="read_email", arguments={})]),
                _reply(calls=[ToolCall(id="2", name="send", arguments={"to": "<<EMAIL_1>>"})]),
            ]
        )
        with (
            patch.object(agent.service, "llm_service", llm),
            patch.object(agent, "record_pass", new=AsyncMock()) as passed,
            patch.object(agent, "record_reinsertion", new=AsyncMock()),
        ):
            outcome = await agent.run_agent(mock_db, uuid7(), [], [read, write])

        sent = llm.complete.await_args_list[1].kwargs["messages"][-1].content
        assert sent == "From: <<EMAIL_1>>"
        assert isinstance(outcome, AgentSuspended) and outcome.arguments == {"to": "ada@x.com"}
        assert outcome.state["messages"][1]["content"] == "From: ada@x.com"  # saved unmasked
        assert passed.await_count == 1
