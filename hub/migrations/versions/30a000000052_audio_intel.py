"""Add BPM/musical key columns on `track_files` and `track_audio_analyses` cache table for GPU vocal analysis."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "30a000000052"
down_revision = "30a000000051"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("track_files", sa.Column("bpm", sa.Integer, nullable=True))
    op.add_column("track_files", sa.Column("musical_key", sa.String(8), nullable=True))
    op.add_column("track_files", sa.Column("features_checked_at", sa.DateTime, nullable=True))

    op.create_table(
        "track_audio_analyses",
        sa.Column("file_uid", sa.String(36), sa.ForeignKey("track_files.uid", ondelete="CASCADE"), primary_key=True),
        sa.Column("track_id", sa.Integer, sa.ForeignKey("tracks.id", ondelete="CASCADE"), nullable=False),
        sa.Column("vocal_ratio", sa.Float, nullable=True),
        sa.Column("language", sa.String(16), nullable=True),
        sa.Column("transcript_json", JSONB, nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column("lyrics_hash", sa.String(32), nullable=True),
        sa.Column("lyrics_match_ratio", sa.Float, nullable=True),
        sa.Column("suggested_offset_ms", sa.Integer, nullable=True),
        sa.Column("censor_hits_json", JSONB, nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column("checked_at", sa.DateTime, nullable=False, server_default=sa.func.now()),
    )
    op.create_index("ix_track_audio_analyses_track_id", "track_audio_analyses", ["track_id"])


def downgrade() -> None:
    op.drop_index("ix_track_audio_analyses_track_id", table_name="track_audio_analyses")
    op.drop_table("track_audio_analyses")
    op.drop_column("track_files", "features_checked_at")
    op.drop_column("track_files", "musical_key")
    op.drop_column("track_files", "bpm")
