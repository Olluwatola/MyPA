from fastcrud import FastCRUD

from ..models.llm_usage import LlmUsage
from ..schemas.llm_usage import (
    LlmUsageCreateInternal,
    LlmUsageDelete,
    LlmUsageRead,
    LlmUsageUpdate,
    LlmUsageUpdateInternal,
)

# Append-only ledger: only `.create()` is ever used (by core/llm/usage.py). Period totals are a
# plain SUM/GROUP BY in core/llm/usage.py, not through FastCRUD.
CRUDLlmUsage = FastCRUD[
    LlmUsage,
    LlmUsageCreateInternal,
    LlmUsageUpdate,
    LlmUsageUpdateInternal,
    LlmUsageDelete,
    LlmUsageRead,
]
crud_llm_usage = CRUDLlmUsage(LlmUsage)
