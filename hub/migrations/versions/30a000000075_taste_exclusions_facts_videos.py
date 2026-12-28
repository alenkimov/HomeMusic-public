"""Add taste_exclusions, song_facts_cache, and music_video_cache tables."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "30a000000075"
down_revision = "30a000000074"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "taste_exclusions",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("target_type", sa.String(length=16), nullable=False),
        sa.Column("target_key", sa.String(length=160), nullable=False),
        sa.Column("track_id", sa.Integer(), nullable=True),
        sa.Column("playlist_id", sa.Integer(), nullable=True),
        sa.Column("ref", sa.String(length=128), nullable=True),
        sa.Column("nd_song_id", sa.String(length=64), nullable=True),
        sa.Column("title", sa.String(length=512), nullable=True),
        sa.Column("artist", sa.String(length=512), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["playlist_id"], ["playlists.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["track_id"], ["tracks.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("user_id", "target_key", name="uq_taste_exclusions_user_target"),
    )
    op.create_index("ix_taste_exclusions_playlist_id", "taste_exclusions", ["playlist_id"])
    op.create_index("ix_taste_exclusions_track_id", "taste_exclusions", ["track_id"])
    op.create_index("ix_taste_exclusions_user_id", "taste_exclusions", ["user_id"])

    op.create_table(
        "song_facts_cache",
        sa.Column("lookup_key", sa.String(length=256), nullable=False),
        sa.Column("track_id", sa.Integer(), nullable=True),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("genius_song_id", sa.Integer(), nullable=True),
        sa.Column("genius_url", sa.String(length=512), nullable=True),
        sa.Column("source_lang", sa.String(length=16), nullable=True),
        sa.Column("payload_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("ru_json", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("translated_model", sa.String(length=120), nullable=True),
        sa.Column("fetched_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["track_id"], ["tracks.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("lookup_key"),
    )
    op.create_index("ix_song_facts_cache_genius_song_id", "song_facts_cache", ["genius_song_id"])
    op.create_index("ix_song_facts_cache_track_id", "song_facts_cache", ["track_id"])

    op.create_table(
        "music_video_cache",
        sa.Column("lookup_key", sa.String(length=256), nullable=False),
        sa.Column("track_id", sa.Integer(), nullable=True),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("youtube_id", sa.String(length=24), nullable=True),
        sa.Column("title", sa.String(length=512), nullable=True),
        sa.Column("channel", sa.String(length=256), nullable=True),
        sa.Column("duration_s", sa.Integer(), nullable=True),
        sa.Column("thumbnail_url", sa.String(length=1024), nullable=True),
        sa.Column("source", sa.String(length=32), nullable=True),
        sa.Column("fetched_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["track_id"], ["tracks.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("lookup_key"),
    )
    op.create_index("ix_music_video_cache_track_id", "music_video_cache", ["track_id"])
    op.create_index("ix_music_video_cache_youtube_id", "music_video_cache", ["youtube_id"])


def downgrade() -> None:
    op.drop_index("ix_music_video_cache_youtube_id", table_name="music_video_cache")
    op.drop_index("ix_music_video_cache_track_id", table_name="music_video_cache")
    op.drop_table("music_video_cache")

    op.drop_index("ix_song_facts_cache_track_id", table_name="song_facts_cache")
    op.drop_index("ix_song_facts_cache_genius_song_id", table_name="song_facts_cache")
    op.drop_table("song_facts_cache")

    op.drop_index("ix_taste_exclusions_user_id", table_name="taste_exclusions")
    op.drop_index("ix_taste_exclusions_track_id", table_name="taste_exclusions")
    op.drop_index("ix_taste_exclusions_playlist_id", table_name="taste_exclusions")
    op.drop_table("taste_exclusions")
