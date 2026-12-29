"""Unit tests for the Settings "Privacy" memory routes (api/v1/memory.py, Feature Fc):
list is user-scoped and paginates; delete-one 404s on a missing/other-user item; delete-all
returns the count and hard-deletes every item the user owns. CRUD is mocked."""

from unittest.mock import AsyncMock, patch

import pytest
from uuid6 import uuid7

from src.app.api.v1.memory import erase_all_memory, erase_memory, read_memory
from src.app.core.exceptions.http_exceptions import NotFoundException

MODULE = "src.app.api.v1.memory"


class TestReadMemory:
    @pytest.mark.asyncio
    async def test_user_scoped_and_newest_first(self, mock_db, current_user_dict):
        with patch(f"{MODULE}.crud_memory_extraction_records") as mock_crud:
            mock_crud.get_multi = AsyncMock(return_value={"data": [], "total_count": 0})
            await read_memory(current_user=current_user_dict, db=mock_db, page=2, items_per_page=10)

        kwargs = mock_crud.get_multi.call_args.kwargs
        assert kwargs["user_id"] == current_user_dict["id"]
        assert kwargs["offset"] == 10 and kwargs["limit"] == 10
        assert kwargs["sort_columns"] == ["created_at", "id"]
        assert kwargs["sort_orders"] == ["desc", "desc"]


class TestEraseMemory:
    @pytest.mark.asyncio
    async def test_other_users_item_is_404(self, mock_db, current_user_dict):
        with patch(f"{MODULE}.crud_memory_extraction_records") as mock_crud:
            mock_crud.get = AsyncMock(return_value=None)  # opaque: missing or another user's
            mock_crud.db_delete = AsyncMock()
            with pytest.raises(NotFoundException):
                await erase_memory(memory_id=uuid7(), current_user=current_user_dict, db=mock_db)
            mock_crud.db_delete.assert_not_called()
            # The lookup is scoped to the caller — never reveals another user's item exists.
            assert mock_crud.get.call_args.kwargs["user_id"] == current_user_dict["id"]

    @pytest.mark.asyncio
    async def test_owned_item_hard_deleted(self, mock_db, current_user_dict):
        memory_id = uuid7()
        with patch(f"{MODULE}.crud_memory_extraction_records") as mock_crud:
            mock_crud.get = AsyncMock(return_value={"id": memory_id, "user_id": current_user_dict["id"]})
            mock_crud.db_delete = AsyncMock()
            await erase_memory(memory_id=memory_id, current_user=current_user_dict, db=mock_db)
            mock_crud.db_delete.assert_called_once_with(db=mock_db, id=memory_id)


class TestEraseAllMemory:
    @pytest.mark.asyncio
    async def test_returns_count_and_deletes_scoped(self, mock_db, current_user_dict):
        with (
            patch(f"{MODULE}.crud_memory_extraction_records") as mock_crud,
            patch(f"{MODULE}.delete_conversations", AsyncMock(return_value=2)) as chats,
        ):
            mock_crud.count = AsyncMock(return_value=3)
            mock_crud.db_delete = AsyncMock()
            result = await erase_all_memory(current_user=current_user_dict, db=mock_db)

        assert result == {"deleted": 3, "conversations": 2}
        chats.assert_awaited_once_with(mock_db, current_user_dict["id"])
        assert mock_crud.db_delete.call_args.kwargs == {
            "db": mock_db,
            "allow_multiple": True,
            "commit": False,
            "user_id": current_user_dict["id"],
        }

    @pytest.mark.asyncio
    async def test_nothing_to_delete_skips_db_delete(self, mock_db, current_user_dict):
        with (
            patch(f"{MODULE}.crud_memory_extraction_records") as mock_crud,
            patch(f"{MODULE}.delete_conversations", AsyncMock(return_value=0)),
        ):
            mock_crud.count = AsyncMock(return_value=0)
            mock_crud.db_delete = AsyncMock()
            result = await erase_all_memory(current_user=current_user_dict, db=mock_db)

        assert result == {"deleted": 0, "conversations": 0}
        mock_crud.db_delete.assert_not_called()
