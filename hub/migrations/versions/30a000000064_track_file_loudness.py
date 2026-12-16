"""Add EBU R128 loudness and silence boundary columns on `track_files`."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "30a000000064"
down_revision = "30a000000063"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("track_files", sa.Column("loudness_lufs", sa.Float(), nullable=True))
    op.add_column("track_files", sa.Column("sample_peak", sa.Float(), nullable=True))
    op.add_column("track_files", sa.Column("music_start_ms", sa.Integer(), nullable=True))
    op.add_column("track_files", sa.Column("music_end_ms", sa.Integer(), nullable=True))
    op.add_column("track_files", sa.Column("loudness_checked_at", sa.DateTime(), nullable=True))


def downgrade() -> None:
    op.drop_column("track_files", "loudness_checked_at")
    op.drop_column("track_files", "music_end_ms")
    op.drop_column("track_files", "music_start_ms")
    op.drop_column("track_files", "sample_peak")
    op.drop_column("track_files", "loudness_lufs")
