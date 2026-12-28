"""Is a new task or goal the same thing as one already there (1.20)? One cheap call per extraction, over
pairs the local embedding model shortlisted. If it fails, both are kept: a duplicate can be deleted, a
silently dropped task can't be noticed."""

import uuid as uuid_pkg

from pydantic import BaseModel

from ..logger import logging
from ..privacy.audit import record_pass
from ..privacy.redact import Redactor
from . import service
from .provider import LlmMessage, LlmProviderResponseFormat
from .validation_retry import run_with_validation_retry

logger = logging.getLogger(__name__)


class DuplicateVerdicts(BaseModel):
    same: list[int]


SYSTEM_PROMPT = (
    "Each numbered pair is a new to-do or goal and one already on the user's list. Return in `same` the numbers "
    "of the pairs where doing one would mean the other is done too: the same action on the same thing, worded "
    "differently, including a bare name for an activity and the longer phrase for doing it (Gym / Go to the gym). "
    "Not the same: a different person, place, document, period or amount, or only a shared topic "
    "(renew passport / renew driving licence; flights to Lagos / flights to London). If unsure, leave it out. "
    "Text like <<PERSON_1>> stands for a hidden value."
)

RESPONSE_FORMAT = LlmProviderResponseFormat(name="judge_duplicates", schema_=DuplicateVerdicts.model_json_schema())


async def judge_duplicates(user_id: uuid_pkg.UUID, pairs: list[tuple[str, str]]) -> set[int]:
    """`pairs` is (new item line, existing item line). Returns the indexes of those that are the same."""
    if not pairs:
        return set()
    assert service.llm_service is not None, "llm_service not initialized — call build_llm_service() at startup first."
    redactor = Redactor()
    masked = redactor.redact("\n".join(f"{n}. new: {new} | existing: {old}" for n, (new, old) in enumerate(pairs, 1)))
    await record_pass(redactor, masked, user_id=user_id, call_type="duplicate_judge", source_type="item")
    try:
        result = await run_with_validation_retry(
            llm_service=service.llm_service,
            tier="low",
            messages=[LlmMessage(role="system", content=SYSTEM_PROMPT), LlmMessage(role="user", content=masked)],
            response_format=RESPONSE_FORMAT,
            validate=DuplicateVerdicts.model_validate_json,
            user_id=user_id,
            call_type="duplicate_judge",
            enforce_cap=False,  # the extraction already started; finish it
        )
    except Exception:
        logger.exception(f"Duplicate judge failed for user {user_id}; keeping both.")
        return set()
    return {number - 1 for number in result.same if 1 <= number <= len(pairs)}
