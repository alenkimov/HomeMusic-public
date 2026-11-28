"""How alike two files sound is kept as a number, pair by pair (`recording_likeness`), and a file says it was compared
(`track_files.compared`) — in place of one record of the cache holding every pair of the same recording without
how alike they were. The pairs are found again by the worker's pass: every file is compared anew once.

Revision ID: 30a000000021
Revises: 30a000000020
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = '30a000000021'
down_revision: Union[str, None] = '30a000000020'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "recording_likeness",
        sa.Column("file_a", sa.Integer, sa.ForeignKey("track_files.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("file_b", sa.Integer, sa.ForeignKey("track_files.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("likeness", sa.Float, nullable=False),
        sa.CheckConstraint("file_a < file_b", name="ck_recording_likeness_order"),
    )
    op.create_index("ix_recording_likeness_file_b", "recording_likeness", ["file_b"])
    op.add_column("track_files", sa.Column("compared", sa.Boolean, nullable=False, server_default="false"))
    op.execute("DELETE FROM catalog_cache WHERE key = 'acoustic:doubles'")


def downgrade() -> None:
    op.drop_column("track_files", "compared")
    op.drop_index("ix_recording_likeness_file_b", table_name="recording_likeness")
    op.drop_table("recording_likeness")
