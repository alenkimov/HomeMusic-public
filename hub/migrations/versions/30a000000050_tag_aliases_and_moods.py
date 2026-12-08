"""Add `tag_aliases` table for canonical tag resolution and `tracks.moods_checked_at` for GPU mood inference."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "30a000000050"
down_revision = "30a000000049"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "tag_aliases",
        sa.Column("raw_key", sa.String(128), primary_key=True),
        sa.Column("sample", sa.String(128), nullable=False),
        sa.Column("targets_json", JSONB, nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column("status", sa.String(16), nullable=False, server_default="pending"),
        sa.Column("by", sa.String(16), nullable=False, server_default="pending"),
        sa.Column("seen_count", sa.Integer, nullable=False, server_default="1"),
        sa.Column("updated_at", sa.DateTime, nullable=False, server_default=sa.func.now()),
    )
    op.create_index("ix_tag_aliases_status", "tag_aliases", ["status"])
    op.add_column("tracks", sa.Column("moods_checked_at", sa.DateTime, nullable=True))


def downgrade() -> None:
    op.drop_column("tracks", "moods_checked_at")
    op.drop_index("ix_tag_aliases_status", table_name="tag_aliases")
    op.drop_table("tag_aliases")
