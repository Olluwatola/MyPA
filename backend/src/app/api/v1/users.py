from datetime import UTC, datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Response, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.ext.asyncio import AsyncSession

from ...api.dependencies import get_current_user
from ...core.db.database import async_get_db
from ...core.exceptions.http_exceptions import (
    BadRequestException,
    DuplicateValueException,
    NotFoundException,
    UnauthorizedException,
)
from ...core.security import (
    blacklist_token,
    create_refresh_token,
    decode_token_ignoring_expiry,
    get_password_hash,
    oauth2_scheme,
    verify_password,
)
from ...crud.crud_users import crud_users
from ...schemas.user import UserCreate, UserCreateInternal, UserRead
from .login import _set_refresh_cookie

router = APIRouter(tags=["users"])


class PasswordChangeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    current_password: str
    new_password: Annotated[str, Field(min_length=8, examples=["Str1ngst!"])]


@router.post("/register", response_model=UserRead, status_code=201)
async def write_user(user: UserCreate, db: Annotated[AsyncSession, Depends(async_get_db)]) -> dict[str, Any]:
    email_row = await crud_users.exists(db=db, email=user.email)
    if email_row:
        raise DuplicateValueException("Email is already registered")

    user_internal_dict = user.model_dump()
    user_internal_dict["hashed_password"] = get_password_hash(password=user_internal_dict.pop("password"))

    user_internal = UserCreateInternal(**user_internal_dict)
    created_user = await crud_users.create(db=db, object=user_internal, schema_to_select=UserRead)

    if created_user is None:
        raise NotFoundException("Failed to create user")

    return created_user


@router.get("/users/me", response_model=UserRead, status_code=200)
async def read_current_user(current_user: Annotated[dict, Depends(get_current_user)]) -> dict:
    return current_user


@router.patch("/users/me/password", status_code=status.HTTP_204_NO_CONTENT)
async def patch_current_user_password(
    body: PasswordChangeRequest,
    response: Response,
    current_user: Annotated[dict, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(async_get_db)],
) -> None:
    # OAuth-only users never set a password — there's nothing to verify against.
    if not current_user["hashed_password"]:
        raise BadRequestException("Password is set via Google for this account.")

    if not await verify_password(body.current_password, current_user["hashed_password"]):
        raise UnauthorizedException("Current password is incorrect.")

    await crud_users.update(
        db=db,
        object={"hashed_password": get_password_hash(body.new_password), "password_changed_at": datetime.now(UTC)},
        id=current_user["id"],
    )
    # Every older token is now refused; this device gets a new refresh cookie and carries on through 401 -> refresh.
    refresh_token, _ = await create_refresh_token(user_id=current_user["id"])
    _set_refresh_cookie(response, refresh_token)


@router.delete("/users/me", status_code=status.HTTP_204_NO_CONTENT)
async def erase_current_user(
    current_user: Annotated[dict, Depends(get_current_user)],
    access_token: Annotated[str, Depends(oauth2_scheme)],
    db: Annotated[AsyncSession, Depends(async_get_db)],
    response: Response,
) -> None:
    """Delete the account for good. Every child table FKs users.id ON DELETE CASCADE
    (integration_connection, conversations/messages, memory + its embeddings, telegram_link,
    notion_*, goals, tasks, …), so the hard delete takes the user's data with it — this is the
    PRD's memory-deletion path. The current access token is blacklisted so it can't be replayed
    before it expires."""
    access_payload = decode_token_ignoring_expiry(access_token)
    if access_payload:
        await blacklist_token(access_payload, db)

    await crud_users.db_delete(db=db, id=current_user["id"])
    response.delete_cookie(key="refresh_token", path="/api/v1")
