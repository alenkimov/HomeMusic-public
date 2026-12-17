"""Roles, moderator permissions, per-user quotas, upload sandbox, track reports, and social profiles."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "30a000000066"
down_revision = "30a000000065"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # 1. Users: roles, permissions, quotas, and social profile fields
    op.add_column("users", sa.Column("role", sa.String(16), nullable=False, server_default="user"))
    op.add_column("users", sa.Column("permissions", JSONB, nullable=False, server_default=sa.text("'[]'::jsonb")))
    op.add_column("users", sa.Column("quota_tracks", sa.Integer(), nullable=True))
    op.add_column("users", sa.Column("quota_download_gb", sa.Float(), nullable=True))
    op.add_column("users", sa.Column("quota_upload_gb", sa.Float(), nullable=True))
    op.add_column("users", sa.Column("quota_upload_files", sa.Integer(), nullable=True))
    op.add_column("users", sa.Column("bio", sa.String(240), nullable=True))
    op.add_column("users", sa.Column("avatar_image", sa.LargeBinary(), nullable=True))
    op.add_column("users", sa.Column("avatar_key", sa.String(16), nullable=True))
    op.add_column("users", sa.Column("banner_image", sa.LargeBinary(), nullable=True))
    op.add_column("users", sa.Column("banner_key", sa.String(16), nullable=True))
    op.add_column("users", sa.Column("show_stats", sa.Boolean(), nullable=False, server_default=sa.text("true")))
    op.add_column("users", sa.Column("show_playlists", sa.Boolean(), nullable=False, server_default=sa.text("true")))
    op.add_column("users", sa.Column("show_online", sa.Boolean(), nullable=False, server_default=sa.text("true")))
    op.execute("UPDATE users SET role = 'admin' WHERE is_admin = true")

    # 2. Playlists: visibility + saved/liked public playlists
    op.add_column("playlists", sa.Column("is_public", sa.Boolean(), nullable=False, server_default=sa.text("true")))
    op.create_table(
        "saved_playlists",
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("playlist_id", sa.Integer(), sa.ForeignKey("playlists.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.text("now()")),
    )
    op.create_index("ix_saved_playlists_playlist_id", "saved_playlists", ["playlist_id"])

    # 3. Library: personal upload sandbox + cached file size for fast quotas
    op.add_column("tracks", sa.Column("personal_only", sa.Boolean(), nullable=False, server_default=sa.text("false")))
    op.add_column("track_files", sa.Column("size_bytes", sa.BigInteger(), nullable=True))

    # 4. User reports reviewed in «Наведение порядка»
    op.create_table(
        "track_reports",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("track_id", sa.Integer(), sa.ForeignKey("tracks.id", ondelete="CASCADE"), nullable=False),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("reason", sa.String(32), nullable=False),
        sa.Column("comment", sa.String(300), nullable=False, server_default=""),
        sa.Column("status", sa.String(16), nullable=False, server_default="open"),
        sa.Column("resolved_by", sa.Integer(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("resolved_at", sa.DateTime(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.text("now()")),
    )
    op.create_index("ix_track_reports_track_id", "track_reports", ["track_id"])
    op.create_index("ix_track_reports_user_id", "track_reports", ["user_id"])
    op.create_index("ix_track_reports_status", "track_reports", ["status"])
    op.create_index("ix_track_reports_created_at", "track_reports", ["created_at"])
    op.create_index("ix_track_reports_status_created", "track_reports", ["status", "created_at"])


def downgrade() -> None:
    op.drop_table("track_reports")
    op.drop_column("track_files", "size_bytes")
    op.drop_column("tracks", "personal_only")
    op.drop_table("saved_playlists")
    op.drop_column("playlists", "is_public")
    for col in (
        "show_online", "show_playlists", "show_stats",
        "banner_key", "banner_image", "avatar_key", "avatar_image", "bio",
        "quota_upload_files", "quota_upload_gb", "quota_download_gb", "quota_tracks",
        "permissions", "role",
    ):
        op.drop_column("users", col)
