"""Unit tests for the Notion ARQ job functions (core/notion/jobs.py): Retry-on-transient
-failure behavior (mirrors test_integration_jobs.py's pattern) and per-block fault
isolation for a multi-block edit event."""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from arq import Retry
from uuid6 import uuid7

MODULE = "src.app.core.notion.jobs"


class TestRunNotionInitialExtraction:
    @pytest.mark.asyncio
    async def test_unresolvable_page_is_skipped_not_retried(self):
        from src.app.core.notion.jobs import run_notion_initial_extraction

        with (
            patch(f"{MODULE}.local_session") as mock_session_factory,
            patch(f"{MODULE}.resolve_user_for_page", new=AsyncMock(return_value=None)),
            patch(f"{MODULE}.run_initial_extraction", new=AsyncMock()) as mock_run,
        ):
            mock_session_factory.return_value.__aenter__.return_value = AsyncMock()
            await run_notion_initial_extraction({"job_try": 1}, "page-1")

        mock_run.assert_not_called()

    @pytest.mark.asyncio
    async def test_transient_failure_raises_retry(self):
        from src.app.core.notion.jobs import run_notion_initial_extraction

        with (
            patch(f"{MODULE}.local_session") as mock_session_factory,
            patch(f"{MODULE}.resolve_user_for_page", new=AsyncMock(return_value=(uuid7(), "token"))),
            patch(f"{MODULE}.run_initial_extraction", new=AsyncMock(side_effect=RuntimeError("boom"))),
        ):
            mock_session_factory.return_value.__aenter__.return_value = AsyncMock()
            with pytest.raises(Retry):
                await run_notion_initial_extraction({"job_try": 1}, "page-1")


class TestProcessNotionContentUpdated:
    @pytest.mark.asyncio
    async def test_one_bad_block_does_not_abort_the_rest(self):
        """Per-block fault isolation — matches every other per-item loop in this
        codebase (process_gmail_notification, run_onboarding_ingestion, etc.)."""
        from src.app.core.notion.jobs import process_notion_content_updated

        with (
            patch(f"{MODULE}.local_session") as mock_session_factory,
            patch(f"{MODULE}.resolve_user_for_page", new=AsyncMock(return_value=(uuid7(), "token"))),
            patch(f"{MODULE}.fetch_all_blocks_recursive", new=AsyncMock(return_value=[])),
            patch(f"{MODULE}.record_notion_page_access", new=AsyncMock()) as mock_access,
            patch(f"{MODULE}.masked_page_context", new=AsyncMock(return_value=(None, "page"))),
            patch(
                f"{MODULE}.process_changed_block", new=AsyncMock(side_effect=[RuntimeError("boom"), None])
            ) as mock_process,
        ):
            mock_session_factory.return_value.__aenter__.return_value = AsyncMock()
            ctx = {"job_try": 1, "redis": AsyncMock()}
            await process_notion_content_updated(ctx, "page-1", ["block-1", "block-2"])

        assert mock_process.call_count == 2
        mock_access.assert_awaited_once()  # one access-audit row per page read (1.10.10 §5.3)

    @pytest.mark.asyncio
    async def test_fetch_failure_raises_retry(self):
        from src.app.core.notion.jobs import process_notion_content_updated

        with (
            patch(f"{MODULE}.local_session") as mock_session_factory,
            patch(f"{MODULE}.resolve_user_for_page", new=AsyncMock(return_value=(uuid7(), "token"))),
            patch(f"{MODULE}.fetch_all_blocks_recursive", new=AsyncMock(side_effect=RuntimeError("boom"))),
        ):
            mock_session_factory.return_value.__aenter__.return_value = AsyncMock()
            ctx = {"job_try": 1, "redis": AsyncMock()}
            with pytest.raises(Retry):
                await process_notion_content_updated(ctx, "page-1", ["block-1"])


class TestReconcileNotionPages:
    @pytest.mark.asyncio
    async def test_no_active_users_skips_entirely(self):
        from src.app.core.notion.jobs import reconcile_notion_pages

        with (
            patch(f"{MODULE}.local_session") as mock_session_factory,
            patch(f"{MODULE}._active_notion_user_ids", new=AsyncMock(return_value=set())),
            patch(f"{MODULE}.crud_notion_connection") as mock_conn,
        ):
            mock_session_factory.return_value.__aenter__.return_value = AsyncMock()
            mock_conn.get_multi = AsyncMock()
            await reconcile_notion_pages({"redis": AsyncMock()})

        mock_conn.get_multi.assert_not_called()

    @pytest.mark.asyncio
    async def test_one_bad_connection_does_not_abort_the_sweep(self):
        from src.app.core.notion.jobs import reconcile_notion_pages

        user_id = uuid7()
        connections = {"data": [{"id": uuid7(), "user_id": user_id}, {"id": uuid7(), "user_id": user_id}]}
        with (
            patch(f"{MODULE}.local_session") as mock_session_factory,
            patch(f"{MODULE}._active_notion_user_ids", new=AsyncMock(return_value={user_id})),
            patch(f"{MODULE}.crud_notion_connection") as mock_conn,
            patch(f"{MODULE}._briefing_user_ids", new=AsyncMock(return_value=set())),
            patch(
                f"{MODULE}.reconcile_notion_connection", new=AsyncMock(side_effect=[RuntimeError("boom"), None])
            ) as mock_reconcile,
        ):
            mock_session_factory.return_value.__aenter__.return_value = AsyncMock()
            mock_conn.get_multi = AsyncMock(return_value=connections)
            await reconcile_notion_pages({"redis": AsyncMock()})

        assert mock_reconcile.call_count == 2

    @pytest.mark.asyncio
    async def test_skips_users_who_get_a_briefing(self):
        """Required proof (d), cron half: briefing users are re-checked before each briefing
        instead; users with the briefing off are still covered."""
        from src.app.core.notion.jobs import reconcile_notion_pages

        briefing_user, other_user = uuid7(), uuid7()
        off_connection = {"id": uuid7(), "user_id": other_user}
        connections = {"data": [{"id": uuid7(), "user_id": briefing_user}, off_connection]}
        with (
            patch(f"{MODULE}.local_session") as mock_session_factory,
            patch(f"{MODULE}._active_notion_user_ids", new=AsyncMock(return_value={briefing_user, other_user})),
            patch(f"{MODULE}._briefing_user_ids", new=AsyncMock(return_value={briefing_user})),
            patch(f"{MODULE}.crud_notion_connection") as mock_conn,
            patch(f"{MODULE}.reconcile_notion_connection", new=AsyncMock()) as mock_reconcile,
        ):
            mock_session_factory.return_value.__aenter__.return_value = AsyncMock()
            mock_conn.get_multi = AsyncMock(return_value=connections)
            await reconcile_notion_pages({"redis": AsyncMock()})

        mock_reconcile.assert_awaited_once()
        assert mock_reconcile.call_args.args[2] is off_connection

    @pytest.mark.asyncio
    async def test_briefing_user_query_filters_on_the_switch(self):
        from sqlalchemy.dialects import postgresql

        from src.app.core.notion.jobs import _briefing_user_ids

        db = AsyncMock()
        result = MagicMock()
        result.scalars.return_value.all.return_value = [uuid7()]
        db.execute = AsyncMock(return_value=result)
        ids = await _briefing_user_ids(db)
        sql = str(db.execute.call_args.args[0].compile(dialect=postgresql.dialect()))
        assert "users.briefing_enabled IS true" in sql
        assert len(ids) == 1


class TestReconcileNotionForUser:
    @pytest.mark.asyncio
    async def test_no_connection_returns_false(self):
        from src.app.core.notion.jobs import reconcile_notion_for_user

        with (
            patch(f"{MODULE}.crud_notion_connection") as mock_conn,
            patch(f"{MODULE}.reconcile_notion_connection", new=AsyncMock()) as mock_reconcile,
        ):
            mock_conn.get = AsyncMock(return_value=None)
            assert await reconcile_notion_for_user(AsyncMock(), AsyncMock(), uuid7()) is False
        mock_reconcile.assert_not_called()

    @pytest.mark.asyncio
    async def test_active_connection_is_reconciled(self):
        from src.app.core.notion.jobs import reconcile_notion_for_user

        user_id = uuid7()
        connection = {"id": uuid7(), "user_id": user_id}
        with (
            patch(f"{MODULE}.crud_notion_connection") as mock_conn,
            patch(f"{MODULE}.reconcile_notion_connection", new=AsyncMock()) as mock_reconcile,
        ):
            mock_conn.get = AsyncMock(return_value=connection)
            assert await reconcile_notion_for_user(AsyncMock(), AsyncMock(), user_id) is True
        assert mock_conn.get.call_args.kwargs == {"db": mock_conn.get.call_args.kwargs["db"], "user_id": user_id,
                                                  "revoked_at": None}  # fmt: skip
        assert mock_reconcile.call_args.args[2] is connection
