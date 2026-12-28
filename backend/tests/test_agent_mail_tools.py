"""Contact lookup, mail reading and drafts (1.20). Nothing sends."""

import base64
from email import message_from_bytes
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
from uuid6 import uuid7

from src.app.core.llm import agent_calendar_tools as cal
from src.app.core.llm import agent_mail_tools as mail
from src.app.core.llm.agent import ToolActionFailed
from src.app.core.llm.provider import LlmMessage
from src.app.core.llm.transcript import run_transcript

APP = Path(__file__).parents[1] / "src" / "app"
ORIGINAL = {
    "threadId": "t1",
    "payload": {"headers": [
        {"name": "From", "value": "Ada <ada@x.com>"},
        {"name": "Subject", "value": "Deck"},
        {"name": "Message-ID", "value": "<m1@x.com>"},
    ]},
}
CONNECTION = {"scopes": "https://www.googleapis.com/auth/gmail.compose"}


@pytest.fixture(autouse=True)
def google():
    with (
        patch.object(cal.crud_integration_connections, "get", new=AsyncMock(return_value=CONNECTION)),
        patch.object(cal, "get_valid_access_token", new=AsyncMock(return_value="tok")),
        patch.object(cal.crud_ai_access_audits, "create", new=AsyncMock()),
        patch.object(cal.crud_ai_decision_logs, "create", new=AsyncMock()),
        patch.object(mail, "gmail_get_message", new=AsyncMock(return_value=ORIGINAL)),
    ):
        run_transcript.set([LlmMessage(role="user", content="reply to Ada")])
        yield


class TestDraft:
    @pytest.mark.asyncio
    async def test_a_reply_goes_to_the_sender_and_shows_the_whole_draft(self, mock_db):
        prepared = await mail._prepare_draft(mock_db, uuid7(), {"reply_to": "abc1", "body": "Sending it today."})
        assert "To: ada@x.com\nSubject: Re: Deck\n\nSending it today." in prepared.label

        with patch.object(mail, "gmail_create_draft", new=AsyncMock(return_value="d1")) as save:
            await mail._create_email_draft(mock_db, uuid7(), prepared.arguments)
        _, raw, thread = save.await_args.args
        sent = message_from_bytes(base64.urlsafe_b64decode(raw))
        assert (sent["To"], sent["In-Reply-To"], thread) == ("ada@x.com", "<m1@x.com>", "t1")

    @pytest.mark.asyncio
    async def test_a_made_up_recipient_is_refused(self, mock_db):
        with pytest.raises(ToolActionFailed):
            await mail._prepare_draft(mock_db, uuid7(), {"to": "eve@x.com", "subject": "s", "body": "b"})

    def test_nothing_can_send(self):
        for path in (APP / "core").rglob("*.py"):
            if "google" in path.name or path.name in ("gmail.py", "agent_mail_tools.py"):
                text = path.read_text(encoding="utf-8")
                assert "/send" not in text and "messages/send" not in text, path


class TestFindContact:
    @pytest.mark.asyncio
    async def test_people_the_user_wrote_to_come_first(self, mock_db):
        def message(header: str, value: str) -> dict:
            return {"payload": {"headers": [{"name": header, "value": value}]}}

        with (
            patch.object(mail, "gmail_search", new=AsyncMock(side_effect=[["s1"], ["r1"]])),
            patch.object(
                mail, "gmail_get_message",
                new=AsyncMock(side_effect=[message("To", "Ada <ada@work.com>"), message("From", "Ada <a@old.com>")]),
            ),
            patch.object(mail, "calendar_list_events", new=AsyncMock(return_value=[])),
        ):
            out = await mail._find_contact(mock_db, uuid7(), {"name": "Ada"})
        assert out.index("ada@work.com") < out.index("a@old.com")
        assert "ask the user which one" in out
