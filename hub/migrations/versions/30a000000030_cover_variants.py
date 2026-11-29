"""The pictures an album or a track has been met with: one main (★), the others kept to choose from.

Revision ID: 30a000000030
Revises: 30a000000029
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = '30a000000030'
down_revision: Union[str, None] = '30a000000029'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "cover_variants",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("subject_type", sa.String(8), nullable=False),
        sa.Column("subject_id", sa.Integer(), nullable=False),
        sa.Column("sha", sa.String(64), nullable=False),
        sa.Column("width", sa.Integer(), nullable=False),
        sa.Column("height", sa.Integer(), nullable=False),
        sa.Column("size", sa.Integer(), nullable=False),
        sa.Column("pixels", sa.LargeBinary(), nullable=False),
        sa.Column("sources", postgresql.JSONB(), nullable=False, server_default="[]"),
        sa.Column("main", sa.Boolean(), nullable=False, server_default="false"),
        sa.Column("added_by", sa.Integer(), sa.ForeignKey("users.id", ondelete="SET NULL")),
        sa.Column("added_at", sa.DateTime(), nullable=False),
        sa.UniqueConstraint("subject_type", "subject_id", "sha", name="uq_cover_variant"),
    )
    op.create_index("ix_cover_variants_subject", "cover_variants", ["subject_type", "subject_id"])


def downgrade() -> None:
    op.drop_table("cover_variants")
