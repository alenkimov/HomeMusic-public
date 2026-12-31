"""Add telegram_recent_shares table for external bot social share awareness."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "30a000000078"
down_revision = "30a000000077"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "telegram_recent_shares",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "shared_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column("chat_id", sa.String(length=32), nullable=False),
        sa.Column("sender_telegram_id", sa.String(length=32), nullable=True),
        sa.Column("sender_username", sa.String(length=128), nullable=True),
        sa.Column("ref", sa.String(length=255), nullable=False),
        sa.Column("artist", sa.String(length=512), nullable=False, server_default=""),
        sa.Column("title", sa.String(length=512), nullable=False, server_default=""),
        sa.Column("open_url", sa.String(length=1024), nullable=True),
    )
    op.create_index("ix_telegram_recent_shares_shared_at", "telegram_recent_shares", ["shared_at"])
    op.create_index(
        "ix_telegram_recent_shares_chat_shared",
        "telegram_recent_shares",
        ["chat_id", "shared_at"],
    )


def downgrade() -> None:
    op.drop_index("ix_telegram_recent_shares_chat_shared", table_name="telegram_recent_shares")
    op.drop_index("ix_telegram_recent_shares_shared_at", table_name="telegram_recent_shares")
    op.drop_table("telegram_recent_shares")
