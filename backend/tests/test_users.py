"""Unit tests for user registration, the current-user endpoint, and the Settings "Account"
routes (password change + delete account, Feature Fc)."""

from unittest.mock import AsyncMock, Mock, patch

import pytest
from fastapi import Response

from src.app.api.v1.users import (
    PasswordChangeRequest,
    erase_current_user,
    patch_current_user_password,
    read_current_user,
    write_user,
)
from src.app.core.exceptions.http_exceptions import (
    BadRequestException,
    DuplicateValueException,
    UnauthorizedException,
)
from src.app.schemas.user import UserCreate

MODULE = "src.app.api.v1.users"


class TestWriteUser:
    """POST /api/v1/register"""

    @pytest.mark.asyncio
    async def test_create_user_success(self, mock_db, sample_user_data, sample_user_read):
        user_create = UserCreate(**sample_user_data)

        with patch("src.app.api.v1.users.crud_users") as mock_crud:
            mock_crud.exists = AsyncMock(return_value=False)
            mock_crud.create = AsyncMock(return_value=sample_user_read.model_dump())

            with patch("src.app.api.v1.users.get_password_hash") as mock_hash:
                mock_hash.return_value = "hashed_password"

                result = await write_user(user_create, mock_db)

                assert result == sample_user_read.model_dump()
                mock_crud.exists.assert_called_once_with(db=mock_db, email=user_create.email)
                mock_crud.create.assert_called_once()

    @pytest.mark.asyncio
    async def test_create_user_duplicate_email(self, mock_db, sample_user_data):
        user_create = UserCreate(**sample_user_data)

        with patch("src.app.api.v1.users.crud_users") as mock_crud:
            mock_crud.exists = AsyncMock(return_value=True)

            with pytest.raises(DuplicateValueException, match="Email is already registered"):
                await write_user(user_create, mock_db)


class TestReadCurrentUser:
    """GET /api/v1/users/me"""

    @pytest.mark.asyncio
    async def test_read_current_user(self, current_user_dict):
        result = await read_current_user(current_user_dict)
        assert result == current_user_dict


class TestPatchPassword:
    """PATCH /api/v1/users/me/password"""

    @pytest.mark.asyncio
    async def test_wrong_current_password_401(self, mock_db, current_user_dict):
        body = PasswordChangeRequest(current_password="wrong", new_password="newpass123")
        with (
            patch(f"{MODULE}.crud_users") as mock_crud,
            patch(f"{MODULE}.verify_password", new=AsyncMock(return_value=False)),
        ):
            mock_crud.update = AsyncMock()
            with pytest.raises(UnauthorizedException):
                await patch_current_user_password(body=body, response=Mock(), current_user=current_user_dict, db=mock_db)
            mock_crud.update.assert_not_called()

    @pytest.mark.asyncio
    async def test_oauth_only_user_400(self, mock_db, oauth_user_dict):
        body = PasswordChangeRequest(current_password="whatever", new_password="newpass123")
        with patch(f"{MODULE}.crud_users") as mock_crud:
            mock_crud.update = AsyncMock()
            with pytest.raises(BadRequestException, match="Google"):
                await patch_current_user_password(body=body, response=Mock(), current_user=oauth_user_dict, db=mock_db)
            mock_crud.update.assert_not_called()

    @pytest.mark.asyncio
    async def test_success_rehashes(self, mock_db, current_user_dict):
        body = PasswordChangeRequest(current_password="right", new_password="newpass123")
        with (
            patch(f"{MODULE}.crud_users") as mock_crud,
            patch(f"{MODULE}.verify_password", new=AsyncMock(return_value=True)),
            patch(f"{MODULE}.get_password_hash", return_value="new-hash") as mock_hash,
        ):
            mock_crud.update = AsyncMock()
            response = Mock()
            await patch_current_user_password(body=body, response=response, current_user=current_user_dict, db=mock_db)

        assert response.set_cookie.call_args.kwargs["key"] == "refresh_token"  # this device stays signed in
        mock_hash.assert_called_once_with("newpass123")
        saved = mock_crud.update.call_args.kwargs["object"]
        assert saved["hashed_password"] == "new-hash" and saved["password_changed_at"]
        assert mock_crud.update.call_args.kwargs["id"] == current_user_dict["id"]


class TestEraseCurrentUser:
    """DELETE /api/v1/users/me"""

    @pytest.mark.asyncio
    async def test_blacklists_token_and_hard_deletes(self, mock_db, current_user_dict):
        with (
            patch(f"{MODULE}.crud_users") as mock_crud,
            patch(f"{MODULE}.decode_token_ignoring_expiry", return_value="payload"),
            patch(f"{MODULE}.blacklist_token", new=AsyncMock()) as mock_blacklist,
        ):
            mock_crud.db_delete = AsyncMock()
            await erase_current_user(
                current_user=current_user_dict, access_token="tok", db=mock_db, response=Response()
            )

        mock_blacklist.assert_called_once_with("payload", mock_db)
        mock_crud.db_delete.assert_called_once_with(db=mock_db, id=current_user_dict["id"])
