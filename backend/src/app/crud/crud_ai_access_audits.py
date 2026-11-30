from fastcrud import FastCRUD

from ..models.ai_access_audit import AiAccessAudit
from ..schemas.ai_access_audit import (
    AiAccessAuditCreateInternal,
    AiAccessAuditDelete,
    AiAccessAuditRead,
)

# Append-only — one immutable row per AI access; never updated. `AiAccessAuditCreateInternal`
# reused for the Update/UpdateInternal generic slots (same trick as crud_ai_decision_logs.py).
CRUDAiAccessAudit = FastCRUD[
    AiAccessAudit,
    AiAccessAuditCreateInternal,
    AiAccessAuditCreateInternal,
    AiAccessAuditCreateInternal,
    AiAccessAuditDelete,
    AiAccessAuditRead,
]
crud_ai_access_audits = CRUDAiAccessAudit(AiAccessAudit)
