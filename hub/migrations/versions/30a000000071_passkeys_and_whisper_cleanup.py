"""Add WebAuthn passkeys, ephemeral auth challenges, and purge raw Whisper listener lyrics."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "30a000000071"
down_revision = "30a000000070"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "user_passkeys",
        sa.Column("id", sa.String(length=512), nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("public_key", sa.LargeBinary(), nullable=False),
        sa.Column("sign_count", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("name", sa.String(length=128), nullable=False),
        sa.Column("aaguid", sa.String(length=64), nullable=True),
        sa.Column("transports", JSONB, nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column("device_type", sa.String(length=32), nullable=False, server_default="multiDevice"),
        sa.Column("backed_up", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("last_used_at", sa.DateTime(), nullable=True),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_user_passkeys_user_id", "user_passkeys", ["user_id"])

    op.create_table(
        "auth_challenges",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("kind", sa.String(length=32), nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=True),
        sa.Column("rp_id", sa.String(length=255), nullable=True),
        sa.Column("origin", sa.String(length=512), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("expires_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_auth_challenges_user_id", "auth_challenges", ["user_id"])
    op.create_index("ix_auth_challenges_expires_at", "auth_challenges", ["expires_at"])

    # Hide any previously activated raw Whisper transcripts from listeners (preserving TrackAudioAnalysis)
    op.execute(
        "UPDATE lyrics SET kind = 'none', source = NULL, variant_id = NULL, text_id = NULL, "
        "timing_id = NULL, lines_json = NULL, plain = NULL, search_text = NULL, offset_ms = 0, "
        "pinned = false, text_pinned = false WHERE source = 'whisper'"
    )
    op.execute(
        "DELETE FROM lyric_timings WHERE text_id IN ("
        "SELECT id FROM lyric_texts WHERE NOT is_manual AND sources = '[\"whisper\"]'::jsonb)"
    )
    op.execute("DELETE FROM lyric_texts WHERE NOT is_manual AND sources = '[\"whisper\"]'::jsonb")
    op.execute(
        "UPDATE tidy_proposals SET to_json = '{\"clear\": true}'::jsonb "
        "WHERE kind = 'wrong_lyrics' AND state = 'open'"
    )


def downgrade() -> None:
    op.drop_index("ix_auth_challenges_expires_at", table_name="auth_challenges")
    op.drop_index("ix_auth_challenges_user_id", table_name="auth_challenges")
    op.drop_table("auth_challenges")
    op.drop_index("ix_user_passkeys_user_id", table_name="user_passkeys")
    op.drop_table("user_passkeys")
