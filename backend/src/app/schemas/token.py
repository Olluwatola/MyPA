from pydantic import BaseModel


class Token(BaseModel):
    access_token: str
    token_type: str


class TokenPayload(BaseModel):
    """Decoded JWT claims — `sub` is the user's `id` (UUID, as a string)."""

    sub: str
    jti: str
    exp: int
    iat: float = 0  # tokens from before this claim count as older than any password change
    type: str
