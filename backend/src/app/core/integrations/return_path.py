"""Where an integration OAuth callback sends the browser back to — shared by the Google
(email + calendar) and Notion callbacks.

`/connect` stores `return_to` in a short-lived HttpOnly cookie next to the OAuth state
cookie; the callback reads it back and maps it to a fixed frontend path. Only the two known
values are honored (anything else falls back to Settings), so the redirect target can never
be chosen by the caller — no open redirect.

Every callback outcome (success, denied, bad state, provider failure) ends in a redirect to
the frontend, never a JSON error page on the backend URL, and clears both cookies.
"""

from typing import Literal
from urllib.parse import urlencode

from fastapi import Response
from fastapi.responses import RedirectResponse

from ..config import settings

ReturnTo = Literal["onboarding", "settings"]
IntegrationError = Literal["denied", "state", "failed"]

RETURN_TO_COOKIE = "integrations_return_to"
COOKIE_MAX_AGE_SECONDS = 600


def set_flow_cookies(response: Response, *, state_cookie: str, state: str, return_to: ReturnTo, path: str) -> None:
    """`path` is set explicitly (the router's prefix) so `clear_flow_cookies` can delete
    the exact same cookies — a delete with a different path is silently a no-op."""
    for key, value in ((state_cookie, state), (RETURN_TO_COOKIE, return_to)):
        response.set_cookie(
            key=key,
            value=value,
            httponly=True,
            secure=True,
            samesite="lax",
            path=path,
            max_age=COOKIE_MAX_AGE_SECONDS,
        )


def callback_redirect(
    return_to: str | None, *, state_cookie: str, path: str, step: str, params: dict[str, str]
) -> RedirectResponse:
    """`step` is the onboarding wizard step to land on (`/onboarding?step=<step>`); ignored
    for Settings."""
    if return_to == "onboarding":
        url = f"{settings.FRONTEND_URL}/onboarding?{urlencode({'step': step, **params})}"
    else:
        url = f"{settings.FRONTEND_URL}/settings?{urlencode(params)}"
    return _clear_flow_cookies(RedirectResponse(url=url), state_cookie=state_cookie, path=path)


def login_redirect(*, state_cookie: str, path: str) -> RedirectResponse:
    """The refresh cookie is missing or invalid — the user has to sign in again."""
    return _clear_flow_cookies(
        RedirectResponse(url=f"{settings.FRONTEND_URL}/login"), state_cookie=state_cookie, path=path
    )


def _clear_flow_cookies(response: RedirectResponse, *, state_cookie: str, path: str) -> RedirectResponse:
    for key in (state_cookie, RETURN_TO_COOKIE):
        response.delete_cookie(key=key, path=path, httponly=True, secure=True, samesite="lax")
    return response
