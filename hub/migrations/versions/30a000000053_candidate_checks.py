"""Add `candidate_checks` table for cached AI uncensored-candidate verdicts shown in FindFile."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "30a000000053"
down_revision = "30a000000052"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "candidate_checks",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("track_id", sa.Integer, sa.ForeignKey("tracks.id", ondelete="CASCADE"), nullable=False),
        sa.Column("ref", sa.String(300), nullable=False),
        sa.Column("provider", sa.String(40), nullable=False),
        sa.Column("title", sa.String(300), nullable=False, server_default=""),
        sa.Column("artist", sa.String(300), nullable=False, server_default=""),
        sa.Column("duration_s", sa.Integer, nullable=True),
        sa.Column("codec", sa.String(24), nullable=True),
        sa.Column("bitrate_kbps", sa.Integer, nullable=True),
        sa.Column("verdict", sa.String(24), nullable=False),
        sa.Column("likeness", sa.Float, nullable=True),
        sa.Column("censor_count", sa.Integer, nullable=False, server_default="0"),
        sa.Column("detail", sa.String(300), nullable=False, server_default=""),
        sa.Column("checked_at", sa.DateTime, nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("track_id", "ref", name="uq_candidate_checks_track_ref"),
    )
    op.create_index("ix_candidate_checks_track_id", "candidate_checks", ["track_id"])


def downgrade() -> None:
    op.drop_index("ix_candidate_checks_track_id", table_name="candidate_checks")
    op.drop_table("candidate_checks")
