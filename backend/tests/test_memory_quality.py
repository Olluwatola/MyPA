"""Feature 1.16: what gets remembered, how changes are judged, what is masked before it is sent, and
the Gmail changes that stop mail being lost."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import pytest

from src.app.core.config import Settings
from src.app.core.integrations import jobs
from src.app.core.integrations.gmail import gmail_list_history
from src.app.core.llm import extraction, memory_judge, retrieval
from src.app.core.llm.service import BudgetExceededError
from src.app.core.privacy.redact import Redactor, backup_scan
from src.app.schemas.memory_extraction_record import (
    ExtractedPreference,
    MemoryExtractionResult,
)


@pytest.fixture
def saved():
    """The pipeline with every collaborator stubbed; yields the records it creates."""
    rows = []

    async def _create(db, object, **_):
        rows.append(object)
        return {"id": uuid4(), "summary": object.summary}

    with (
        patch.object(extraction.crud_users, "get", AsyncMock(return_value=None)),
        patch.object(extraction, "load_open_goals", AsyncMock(return_value=[])),
        patch.object(extraction.crud_memory_extraction_records, "create", AsyncMock(side_effect=_create)),
        patch.object(extraction.crud_embeddings, "create", AsyncMock()) as embed_create,
        patch.object(extraction, "embed_text", AsyncMock(return_value=[0.1])),
        patch.object(extraction, "search_similar_memories", AsyncMock(return_value=[])) as search,
        patch.object(extraction, "resolve_candidates", AsyncMock(side_effect=lambda db, spec, uid, c: c)),
        patch.object(extraction, "judge_memories", AsyncMock()) as judge,
    ):
        yield SimpleNamespace(rows=rows, embed=embed_create, search=search, judge=judge)


async def _run(mock_db, result, source_type="conversation", **kwargs):
    with patch.object(extraction, "call_extraction_llm", AsyncMock(return_value=result)):
        return await extraction.run_memory_extraction_pipeline(mock_db, uuid4(), source_type, None, "x", **kwargs)


PREF = ExtractedPreference(category="scheduling", detail="No meetings before 10")


class TestWhatIsSaved:
    @pytest.mark.parametrize("source_type", ["conversation", "email", "notion"])
    @pytest.mark.asyncio
    async def test_nothing_found_saves_nothing(self, mock_db, saved, source_type):
        outcome = await _run(mock_db, MemoryExtractionResult(summary="a greeting"), source_type)
        assert outcome.records == [] and saved.rows == []
        saved.embed.assert_not_called()

    @pytest.mark.asyncio
    async def test_an_empty_event_keeps_its_line_without_a_vector(self, mock_db, saved):
        await _run(mock_db, MemoryExtractionResult(summary="Lunch"), "calendar")
        assert [row.summary for row in saved.rows] == ["Lunch"]
        saved.embed.assert_not_called()

    @pytest.mark.asyncio
    async def test_chat_saves_one_row_per_fact_and_preference(self, mock_db, saved):
        result = MemoryExtractionResult(summary="s", facts=["Sister lives in Leeds"], preferences=[PREF])
        outcome = await _run(mock_db, result)
        assert [row.summary for row in saved.rows] == ["Sister lives in Leeds", "No meetings before 10"]
        assert saved.rows[1].preferences == [PREF] and saved.rows[0].preferences == []
        assert saved.embed.await_count == 2 and outcome.verdicts["add"] == 2
        saved.judge.assert_not_awaited()  # nothing similar stored

    @pytest.mark.asyncio
    async def test_email_never_sets_a_preference(self, mock_db, saved):
        result = MemoryExtractionResult(summary="s", preferences=[PREF])
        assert (await _run(mock_db, result, "email")).records == []

    @pytest.mark.asyncio
    async def test_verdicts_supersede_and_drop(self, mock_db, saved):
        old = SimpleNamespace(id=uuid4(), summary="old")
        saved.search.return_value = [old]
        saved.judge.return_value = [("update", 0), ("none", None), ("delete", 0)]
        mock_db.execute = AsyncMock()

        outcome = await _run(mock_db, MemoryExtractionResult(summary="s", facts=["a", "b", "c"]))

        assert [row.summary for row in saved.rows] == ["a"]  # none and delete add no row
        assert mock_db.execute.await_count == 2 and outcome.superseded_ids == [str(old.id)] * 2
        assert outcome.verdicts == {"add": 0, "update": 1, "delete": 1, "none": 1}


class TestJudge:
    @pytest.mark.asyncio
    async def test_a_number_that_was_not_shown_falls_back_to_add(self):
        reply = memory_judge.MemoryVerdicts(
            verdicts=[
                memory_judge.MemoryVerdict(item=1, action="delete", memory=7),
                memory_judge.MemoryVerdict(item=2, action="update", memory=1),
            ]
        )
        with (
            patch.object(memory_judge.service, "llm_service", object()),
            patch.object(memory_judge, "record_pass", AsyncMock()),
            patch.object(memory_judge, "run_with_validation_retry", AsyncMock(return_value=reply)) as call,
        ):
            judged = await memory_judge.judge_memories(uuid4(), [("a", ["x"]), ("b", ["y"]), ("c", ["z"])])
        assert judged == [("add", None), ("update", 0), ("add", None)]
        assert call.await_args.kwargs["enforce_cap"] is False


class TestHiddenAndDistant:
    @pytest.mark.asyncio
    async def test_retrieval_skips_superseded_and_far_rows(self):
        db = SimpleNamespace(execute=AsyncMock())
        db.execute.return_value = SimpleNamespace(scalars=lambda: SimpleNamespace(all=list))
        with patch.object(retrieval, "embed_text", AsyncMock(return_value=[0.0] * 384)):
            await retrieval.search_similar_memories(db, uuid4(), "q", replaceable_only=True)
        sql = str(db.execute.await_args.args[0])
        assert "superseded_at IS NULL" in sql and "<=>" in sql.split("WHERE")[1]
        assert "source_type" in sql.split("WHERE")[1]


class TestRedaction:
    TEXT = (
        "remind me to call Marlon Quintero on (212) 555-0142, SSN 078-05-1120, post to 14 Larkspur Road, "
        "card 4111 1111 1111 1111, mail ada@acme.test before 5 January"
    )

    def test_round_trip_masks_identifiers_and_names_but_not_dates(self):
        redactor = Redactor("Sam Okoro")
        masked = redactor.redact(self.TEXT + ". Sam will tell marlon.")
        for value in ("Marlon", "Quintero", "marlon", "555-0142", "078-05-1120", "Larkspur", "4111", "ada@", "Sam"):
            assert value not in masked
        assert "5 January" in masked and backup_scan(masked) == 0
        assert redactor.restore(masked) == self.TEXT + ". Sam will tell marlon."
        assert redactor.categories(masked)["SSN"] == 1 and redactor.categories("hello") == {}

    def test_invented_tokens_are_removed_and_own_name_is_known(self):
        redactor = Redactor("Sam Okoro")
        assert redactor.restore("call <<PHONE_9>>now") == "call now"
        assert redactor.restore(redactor.own_tokens[0]) == "Sam Okoro"

    def test_backup_scan_counts_what_is_still_there(self):
        assert backup_scan("number 078 05 1120") >= 1

    @pytest.mark.asyncio
    async def test_extraction_sends_tokens_and_returns_values_and_audits_no_content(self):
        sent, rows = [], []

        async def _call(**kwargs):
            sent.extend(m.content for m in kwargs["messages"])
            return MemoryExtractionResult(summary="Call <<PERSON_1>> on <<PHONE_1>>")

        async def _write(row):
            rows.append(row.model_dump_json())

        with (
            patch.object(extraction.service, "llm_service", object()),
            patch.object(extraction, "run_with_validation_retry", AsyncMock(side_effect=_call)),
            patch("src.app.core.privacy.audit._write", AsyncMock(side_effect=_write)),
        ):
            result = await extraction.call_extraction_llm(uuid4(), "call Marlon on 555-0142", [])

        assert not any("Marlon" in text or "555-0142" in text for text in sent)
        assert result.summary == "Call Marlon on 555-0142"
        assert len(rows) == 2 and not any("Marlon" in row or "555-0142" in row for row in rows)


class TestPubSubSettings:
    @pytest.mark.parametrize(
        "topic,subscription",
        [("secret-name", "projects/p/subscriptions/s"), ("projects/p/topics/t", "")],
    )
    def test_short_names_and_halves_are_refused_without_echoing_values(self, topic, subscription):
        with pytest.raises(ValueError) as error:
            Settings(GOOGLE_PUBSUB_TOPIC=topic, GOOGLE_PUBSUB_SUBSCRIPTION=subscription)
        assert "GOOGLE_PUBSUB_" in str(error.value) and "secret-name" not in str(error.value)
        assert "input_value" not in str(error.value)

    def test_full_paths_and_empty_are_accepted(self):
        Settings(GOOGLE_PUBSUB_TOPIC="", GOOGLE_PUBSUB_SUBSCRIPTION="")
        Settings(GOOGLE_PUBSUB_TOPIC="projects/p/topics/t", GOOGLE_PUBSUB_SUBSCRIPTION="projects/p/subscriptions/s")


class TestNoMailLost:
    @pytest.mark.asyncio
    async def test_history_follows_every_page(self):
        pages = [{"history": [{"n": 1}], "nextPageToken": "p2"}, {"history": [{"n": 2}]}]
        responses = [SimpleNamespace(status_code=200, raise_for_status=lambda: None, json=lambda p=p: p) for p in pages]
        with patch("src.app.core.integrations.gmail._get", AsyncMock(side_effect=responses)) as get:
            assert await gmail_list_history("t", "1") == [{"n": 1}, {"n": 2}]
        assert get.await_args.kwargs["params"]["pageToken"] == "p2"

    @pytest.mark.asyncio
    async def test_renewal_keeps_an_existing_position(self):
        connection = {"external_account_identifier": None, "id": uuid4(), "type": "email", "history_id": "100"}
        watch = {"historyId": "999", "expiration": "9999999999999"}
        with (
            patch.object(jobs, "get_valid_access_token", AsyncMock(return_value="t")),
            patch.object(jobs, "gmail_watch", AsyncMock(return_value=watch)),
            patch.object(jobs.crud_integration_connections, "update", AsyncMock()) as update,
        ):
            await jobs._renew_one_watch(None, connection)
        assert "history_id" not in update.await_args.kwargs["object"]

    @pytest.mark.asyncio
    async def test_daily_cap_leaves_the_position_alone(self, mock_db):
        connection = {"id": uuid4(), "user_id": uuid4(), "revoked_at": None, "history_id": "1"}
        connection["external_account_identifier"] = None

        class _Session:
            async def __aenter__(self):
                return mock_db

            async def __aexit__(self, *_):
                return False

        with (
            patch.object(jobs, "local_session", _Session),
            patch.object(jobs.crud_integration_connections, "get", AsyncMock(return_value=connection)),
            patch.object(jobs.crud_integration_connections, "update", AsyncMock()) as update,
            patch.object(jobs, "get_valid_access_token", AsyncMock(return_value="t")),
            patch.object(
                jobs, "gmail_list_history", AsyncMock(return_value=[{"messagesAdded": [{"message": {"id": "m"}}]}])
            ),
            patch.object(jobs, "gmail_get_message", AsyncMock(return_value={"id": "m", "labelIds": ["STARRED"]})),
            patch.object(jobs, "is_item_unchanged", AsyncMock(return_value=(False, None))),
            patch.object(jobs, "_extract_item", AsyncMock(side_effect=BudgetExceededError("cap"))),
        ):
            await jobs.process_gmail_notification({}, str(connection["id"]), "2")
        update.assert_not_awaited()
