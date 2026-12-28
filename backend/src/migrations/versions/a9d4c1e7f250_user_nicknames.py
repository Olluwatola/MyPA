"""users.nicknames: other names the person goes by

Revision ID: a9d4c1e7f250
Revises: f1b8c3a2d740
"""

import sqlalchemy as sa
from alembic import op

revision = "a9d4c1e7f250"
down_revision = "f1b8c3a2d740"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("users", sa.Column("nicknames", sa.String(100), server_default="", nullable=False))


def downgrade() -> None:
    op.drop_column("users", "nicknames")
