"""«Наведение порядка» does what it is sure of by itself: its look-throughs (`tidy_runs`), and which proposals one
of them did (`tidy_proposals.auto`, `run_id`).

Revision ID: 30a000000019
Revises: 30a000000018
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision: str = '30a000000019'
down_revision: Union[str, None] = '30a000000018'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "tidy_runs",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("started_at", sa.DateTime, nullable=False, server_default=sa.func.now()),
        sa.Column("finished_at", sa.DateTime),
        sa.Column("found", sa.Integer, nullable=False, server_default="0"),
        sa.Column("done", sa.Integer, nullable=False, server_default="0"),
        sa.Column("fused", JSONB, nullable=False, server_default="{}"),
    )
    op.add_column("tidy_proposals", sa.Column("auto", sa.Boolean, nullable=False, server_default="false"))
    op.add_column("tidy_proposals", sa.Column("run_id", sa.Integer, sa.ForeignKey("tidy_runs.id", ondelete="SET NULL")))
    op.create_index("ix_tidy_proposals_run_id", "tidy_proposals", ["run_id"])


def downgrade() -> None:
    op.drop_index("ix_tidy_proposals_run_id", table_name="tidy_proposals")
    op.drop_column("tidy_proposals", "run_id")
    op.drop_column("tidy_proposals", "auto")
    op.drop_table("tidy_runs")
