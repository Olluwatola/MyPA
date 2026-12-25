"""The redaction audit writes. Own short-lived session, never raises: losing an audit row must not
stop extraction (same principle as the token ledger)."""

import uuid as uuid_pkg

from ...crud.crud_ai_redaction_audits import crud_ai_redaction_audits
from ...schemas.ai_redaction_audit import AiRedactionAuditCreateInternal
from ..db.database import local_session
from ..logger import logging
from .redact import Redactor, backup_scan

logger = logging.getLogger(__name__)


async def _write(row: AiRedactionAuditCreateInternal) -> None:
    try:
        async with local_session() as db:
            await crud_ai_redaction_audits.create(db=db, object=row)
    except Exception:
        logger.exception(f"Redaction audit write failed ({row.stage}, user {row.user_id}).")


async def record_pass(
    redactor: Redactor, masked: str, *, user_id: uuid_pkg.UUID, call_type: str, source_type: str
) -> None:
    categories = redactor.categories(masked)
    await _write(
        AiRedactionAuditCreateInternal(
            user_id=user_id,
            stage="pass",
            call_type=call_type,
            source_type=source_type,
            count=sum(categories.values()),
            categories=categories,
            backup_hits=backup_scan(masked),
        )
    )


async def record_reinsertion(redactor: Redactor, *, user_id: uuid_pkg.UUID, call_type: str, source_type: str) -> None:
    labels = redactor.restored_labels()
    await _write(
        AiRedactionAuditCreateInternal(
            user_id=user_id,
            stage="reinsertion",
            call_type=call_type,
            source_type=source_type,
            count=len(labels),
            placeholders=labels,
        )
    )
