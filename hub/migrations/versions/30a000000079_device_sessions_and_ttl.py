"""Add device metadata and last_seen_at to sessions, plus session_idle_days to users."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "30a000000079"
down_revision = "30a000000078"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("sessions", sa.Column("last_seen_at", sa.DateTime(), nullable=True))
    op.execute(
        "UPDATE sessions SET last_seen_at = COALESCE(created_at, (now() AT TIME ZONE 'utc')) WHERE last_seen_at IS NULL"
    )
    op.alter_column(
        "sessions",
        "last_seen_at",
        existing_type=sa.DateTime(),
        nullable=False,
        server_default=sa.text("(now() AT TIME ZONE 'utc')"),
    )
    op.add_column("sessions", sa.Column("platform", sa.String(length=24), nullable=True))
    op.add_column("sessions", sa.Column("device_name", sa.String(length=120), nullable=True))
    op.add_column("sessions", sa.Column("client_label", sa.String(length=120), nullable=True))
    op.add_column("sessions", sa.Column("location_label", sa.String(length=64), nullable=True))
    op.add_column(
        "users",
        sa.Column("session_idle_days", sa.Integer(), nullable=False, server_default="90"),
    )


def downgrade() -> None:
    op.drop_column("users", "session_idle_days")
    op.drop_column("sessions", "location_label")
    op.drop_column("sessions", "client_label")
    op.drop_column("sessions", "device_name")
    op.drop_column("sessions", "platform")
    op.drop_column("sessions", "last_seen_at")
