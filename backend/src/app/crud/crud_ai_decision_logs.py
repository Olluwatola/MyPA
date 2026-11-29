from fastcrud import FastCRUD

from ..models.ai_decision_log import AiDecisionLog
from ..schemas.ai_decision_log import (
    AiDecisionLogCreateInternal,
    AiDecisionLogDelete,
    AiDecisionLogRead,
    AiDecisionLogUpdate,
)

# Append-only — one immutable row per completed agent run; never updated.
CRUDAiDecisionLog = FastCRUD[
    AiDecisionLog,
    AiDecisionLogCreateInternal,
    AiDecisionLogUpdate,
    AiDecisionLogUpdate,
    AiDecisionLogDelete,
    AiDecisionLogRead,
]
crud_ai_decision_logs = CRUDAiDecisionLog(AiDecisionLog)
