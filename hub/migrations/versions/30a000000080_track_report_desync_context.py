"""Add resolution_note and context_json columns to track_reports for karaoke desync reporting."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "30a000000080"
down_revision = "30a000000079"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("track_reports", sa.Column("resolution_note", sa.String(length=300), nullable=True))
    op.add_column("track_reports", sa.Column("context_json", postgresql.JSONB(astext_type=sa.Text()), nullable=True))


def downgrade() -> None:
    op.drop_column("track_reports", "context_json")
    op.drop_column("track_reports", "resolution_note")
