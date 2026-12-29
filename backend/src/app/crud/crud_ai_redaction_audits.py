from fastcrud import FastCRUD

from ..models.ai_redaction_audit import AiRedactionAudit
from ..schemas.ai_redaction_audit import (
    AiRedactionAuditCreateInternal,
    AiRedactionAuditDelete,
    AiRedactionAuditRead,
)

CRUDAiRedactionAudit = FastCRUD[
    AiRedactionAudit,
    AiRedactionAuditCreateInternal,
    AiRedactionAuditDelete,
    AiRedactionAuditDelete,
    AiRedactionAuditDelete,
    AiRedactionAuditRead,
]
crud_ai_redaction_audits = CRUDAiRedactionAudit(AiRedactionAudit)
