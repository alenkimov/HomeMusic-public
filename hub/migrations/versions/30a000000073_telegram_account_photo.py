"""Add cached Telegram profile photo columns to telegram_accounts."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "30a000000073"
down_revision = "30a000000072"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("telegram_accounts", sa.Column("photo", sa.LargeBinary(), nullable=True))
    op.add_column("telegram_accounts", sa.Column("photo_key", sa.String(length=64), nullable=True))
    op.add_column("telegram_accounts", sa.Column("photo_checked_at", sa.DateTime(), nullable=True))


def downgrade() -> None:
    op.drop_column("telegram_accounts", "photo_checked_at")
    op.drop_column("telegram_accounts", "photo_key")
    op.drop_column("telegram_accounts", "photo")
