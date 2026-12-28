from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, status
from pydantic import BaseModel, ConfigDict, EmailStr, Field
from sqlalchemy.ext.asyncio import AsyncSession

from ...core.db.database import async_get_db
from ...core.exceptions.http_exceptions import BadRequestException, RateLimitException
from ...core.password_reset import confirm_is_limited, redeem_token, request_is_limited
from ...core.security import get_password_hash
from ...core.utils import queue
from ...crud.crud_users import crud_users

router = APIRouter(prefix="/password-reset", tags=["auth"])

BAD_LINK = "This link has expired or was already used."


class PasswordResetRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: EmailStr


class PasswordResetRequested(BaseModel):
    status: str


class PasswordResetConfirm(BaseModel):
    model_config = ConfigDict(extra="forbid")

    token: str
    new_password: Annotated[str, Field(min_length=8, examples=["Str1ngst!"])]


@router.post("/request", response_model=PasswordResetRequested, status_code=status.HTTP_202_ACCEPTED)
async def request_password_reset(
    body: PasswordResetRequest, db: Annotated[AsyncSession, Depends(async_get_db)]
) -> dict[str, str]:
    # The same answer and the same steps whether or not the address has an account.
    limited = await request_is_limited(body.email)
    user = await crud_users.get(db=db, email=body.email)
    user_id = str(user["id"]) if user and not limited else ""
    await queue.pool.enqueue_job("send_password_reset_email", user_id)  # type: ignore[union-attr]
    return {"status": "accepted"}


@router.post("/confirm", status_code=status.HTTP_204_NO_CONTENT)
async def confirm_password_reset(
    body: PasswordResetConfirm, db: Annotated[AsyncSession, Depends(async_get_db)]
) -> None:
    if await confirm_is_limited():
        raise RateLimitException("Too many tries. Wait a minute and try again.")
    user = await redeem_token(db, body.token)
    if not user:
        raise BadRequestException(BAD_LINK)
    # password_changed_at ends every session this account has (core/security.py).
    await crud_users.update(
        db=db,
        object={"hashed_password": get_password_hash(body.new_password), "password_changed_at": datetime.now(UTC)},
        id=user["id"],
    )
