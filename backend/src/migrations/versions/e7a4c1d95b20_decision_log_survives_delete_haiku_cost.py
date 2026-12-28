"""keep the decision log when a chat is deleted; price the past Haiku 5.5 rows (1.21)

Revision ID: e7a4c1d95b20
Revises: d5e2a9b7c136
Create Date: 2026-12-28
"""

from collections.abc import Sequence

from alembic import op

revision: str = "e7a4c1d95b20"
down_revision: str | None = "d5e2a9b7c136"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

FK = "ai_decision_log_conversation_id_fkey"


def _log_fk(on_delete: str) -> None:
    op.drop_constraint(FK, "ai_decision_log", type_="foreignkey")
    op.create_foreign_key(FK, "ai_decision_log", "conversation", ["conversation_id"], ["id"], ondelete=on_delete)


def upgrade() -> None:
    _log_fk("SET NULL")
    # These rows were written at $0 because the model had no price. List price, not the amount charged:
    # a one-off exception to "cost is frozen at write time".
    op.execute(
        "UPDATE llm_usage SET cost_usd = (prompt_tokens * 0.10 + completion_tokens * 0.50) / 1000000, "
        "price_version = '2026-12-28' WHERE model = 'anthropic/claude-haiku-5.5' AND cost_usd = 0"
    )


def downgrade() -> None:
    # The corrected costs stay: putting the $0 back would only restore the error.
    _log_fk("CASCADE")
