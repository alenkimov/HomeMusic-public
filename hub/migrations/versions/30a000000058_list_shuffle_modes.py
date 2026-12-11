"""Add `list_shuffle_modes` table for per-list shuffle settings synced across devices."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "30a000000058"
down_revision = "30a000000057"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "list_shuffle_modes",
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("list_key", sa.String(length=128), primary_key=True),
        sa.Column("mode", sa.String(length=8), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("list_shuffle_modes")
