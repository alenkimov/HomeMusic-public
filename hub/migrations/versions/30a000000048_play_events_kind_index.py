"""Composite index on play_events(user_id, kind, ts, id) so favorite/listen scans skip progress rows."""

from __future__ import annotations

from alembic import op

revision = "30a000000048"
down_revision = "30a000000047"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_index("ix_play_events_user_kind_ts", "play_events", ["user_id", "kind", "ts", "id"])


def downgrade() -> None:
    op.drop_index("ix_play_events_user_kind_ts", table_name="play_events")
