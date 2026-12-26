"""Feature 1.18: the date every prompt carries, cc'd mail, and items the assistant already handled."""

from datetime import UTC, datetime
from unittest.mock import AsyncMock, patch
from uuid import uuid4
from zoneinfo import ZoneInfo

import pytest

from src.app.core.briefing.schedule import today_line
from src.app.core.integrations.gmail import Recipients, gmail_recipients, parse_gmail_message, recipient_role
from src.app.core.llm import agent_tools, extraction
from src.app.core.memory.extraction_jobs import format_chat_input
from src.app.core.privacy.redact import Redactor
from src.app.schemas.item_origin import ItemOrigin
from src.app.schemas.memory_extraction_record import ExtractedTaskCandidate, MemoryExtractionResult

NEW_YEARS_EVE = datetime(2026, 12, 31, 23, 30, tzinfo=UTC)
ME = "me@example.test"


def _task(title: str, evidence: str | None = None, asks_user: bool = False) -> ExtractedTaskCandidate:
    return ExtractedTaskCandidate(title=title, evidence=evidence, asks_user=asks_user, confidence=0.9)


class TestDates:
    def test_today_is_the_users_date_across_a_year_boundary(self):
        assert today_line({"timezone": "Africa/Lagos"}, NEW_YEARS_EVE) == (
            "Today is Friday 1 January 2027, 00:30, the user's time zone (Africa/Lagos)."
        )

    def test_each_chat_turn_carries_its_own_date(self):
        turn = {"role": "user", "content": "tomorrow then", "created_at": NEW_YEARS_EVE}
        line = format_chat_input([], [turn], ZoneInfo("America/New_York")).splitlines()[-1]
        assert line == "[Thursday 31 December 2026, 18:30] user: tomorrow then"

    def test_a_time_with_no_offset_is_in_the_users_zone(self):
        parsed = agent_tools._parse_dt("2027-01-01T15:00", NEW_YEARS_EVE, ZoneInfo("Africa/Lagos"))
        assert parsed.astimezone(UTC).hour == 14

    @pytest.mark.asyncio
    async def test_the_extraction_prompt_states_the_sent_date(self):
        with (
            patch.object(extraction.service, "llm_service", object()),
            patch.object(extraction, "record_pass", AsyncMock()),
            patch.object(extraction, "record_reinsertion", AsyncMock()),
            patch.object(
                extraction, "run_with_validation_retry", AsyncMock(return_value=MemoryExtractionResult(summary="s"))
            ) as call,
        ):
            await extraction.call_extraction_llm(
                uuid4(), "body", [], source_type="email", sent_at=NEW_YEARS_EVE, header=f"Cc: {ME}", role="cc"
            )
        system, sent = [message.content for message in call.await_args.kwargs["messages"]]
        assert "This was sent on Thursday 31 December 2026, 23:30" in system and "only copied (Cc)" in system
        assert sent.startswith("Cc: <<EMAIL_1>>\nbody")


class TestRole:
    @pytest.mark.parametrize(
        "to,cc,role",
        [
            (f"Me <{ME.upper()}>", "", "to"),
            ("a@x.test", f'"Doe, Me" <{ME}>', "cc"),
            ("a@x.test", "b@x.test", "neither"),
            ("", "", None),
        ],
    )
    def test_role_from_headers(self, to, cc, role):
        assert recipient_role(Recipients(to=to, cc=cc), [ME]) == role

    def test_headers_stay_out_of_the_content_that_is_fingerprinted(self):
        headers = [{"name": "From", "value": "a@x.test"}, {"name": "CC", "value": ME}]
        message = {"payload": {"headers": headers}}
        assert ME not in parse_gmail_message(message)
        assert gmail_recipients(message, None).header() == f"Cc: {ME}"


class TestOwnName:
    def test_every_spelling_and_the_address_are_marked_as_the_user(self):
        redactor = Redactor("Tola Adeyemi", [ME])
        masked = redactor.redact(f"TOLA and tola: write to {ME}")
        assert "tola" not in masked.lower() and ME not in masked
        assert {redactor.tokens[token] for token in redactor.own_tokens} >= {"TOLA", "tola", ME}

    def test_an_ordinary_word_name_is_masked_only_when_capitalised(self):
        masked = Redactor("Will Stone").redact("Will, we will meet at the stone wall.")
        assert masked.startswith("<<PERSON_") and "we will meet at the stone wall" in masked


class TestGate:
    @pytest.mark.asyncio
    async def test_cc_drops_only_what_does_not_ask_the_user(self):
        result = MemoryExtractionResult(summary="s", tasks=[_task("theirs"), _task("mine", asks_user=True)])
        dropped = await extraction.drop_gated(result, "cc", [])
        assert [t.title for t in result.tasks] == ["mine"] and dropped == {"dropped_cc": 1, "dropped_handled": 0}

    @pytest.mark.asyncio
    async def test_a_second_request_in_the_same_message_survives(self):
        turn = "Add a task to call Ada, and I must  email Bola"
        tasks = [_task("Call Ada", "call Ada"), _task("Email Bola", "email Bola"), _task("Call Ada", "other text")]
        result = MemoryExtractionResult(summary="s", tasks=tasks)
        vectors = {"Call Ada": [1.0, 0.0], "Email Bola": [0.0, 1.0]}
        with patch.object(extraction, "embed_texts", AsyncMock(side_effect=lambda texts: [vectors[t] for t in texts])):
            dropped = await extraction.drop_gated(result, None, [(turn, "Call Ada")])
        assert [t.evidence for t in result.tasks] == ["email Bola", "other text"] and dropped["dropped_handled"] == 1


class TestHandledTitles:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("tool,written", [("create_task", True), ("complete_task", False)])
    async def test_only_created_items_are_recorded_on_the_turn(self, mock_db, tool, written):
        message_id = uuid4()
        agent_tools.current_turn_origin.set(ItemOrigin(kind="chat_agent", ref="c", message_id=message_id))
        with (
            patch.object(agent_tools.crud_messages, "get", AsyncMock(return_value={"handled_titles": ["A"]})),
            patch.object(agent_tools.crud_messages, "update", AsyncMock()) as update,
        ):
            await agent_tools.mark_handled(mock_db, tool, {"title": "B"})
        agent_tools.current_turn_origin.set(None)
        if written:
            update.assert_awaited_once_with(db=mock_db, object={"handled_titles": ["A", "B"]}, id=message_id)
        else:
            update.assert_not_awaited()
