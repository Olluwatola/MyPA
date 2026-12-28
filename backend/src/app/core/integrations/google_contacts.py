"""Read-only search of the user's saved Google contacts (People API)."""

from typing import Any

import httpx

from ..utils.http_retry import execute_with_retry

PEOPLE_SEARCH = "https://people.googleapis.com/v1/people:searchContacts"


async def contacts_search(access_token: str, query: str) -> list[dict[str, Any]]:
    async with httpx.AsyncClient() as client:

        async def _call(text: str) -> httpx.Response:
            return await client.get(
                PEOPLE_SEARCH,
                headers={"Authorization": f"Bearer {access_token}"},
                params={"query": text, "readMask": "names,emailAddresses", "pageSize": 10},
                timeout=30.0,
            )

        await _call("")  # Google asks for an empty request first, to warm its search cache
        response = await execute_with_retry(lambda: _call(query), retryable_status_codes=frozenset({429, 500, 503}))
    response.raise_for_status()
    return [result["person"] for result in response.json().get("results", [])]
