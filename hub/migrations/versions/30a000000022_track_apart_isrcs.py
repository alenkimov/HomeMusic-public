"""Two tracks said to be two recordings (`track_apart`), and the other recording codes a track is known by
(`track_isrcs`). «Разные» answered of a double before is kept as such.

Revision ID: 30a000000022
Revises: 30a000000021
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = '30a000000022'
down_revision: Union[str, None] = '30a000000021'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "track_apart",
        sa.Column("low_id", sa.Integer, sa.ForeignKey("tracks.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("high_id", sa.Integer, sa.ForeignKey("tracks.id", ondelete="CASCADE"), primary_key=True),
    )
    op.create_table(
        "track_isrcs",
        sa.Column("isrc", sa.String(16), primary_key=True),
        sa.Column("track_id", sa.Integer, sa.ForeignKey("tracks.id", ondelete="CASCADE"), nullable=False),
    )
    op.create_index("ix_track_isrcs_track_id", "track_isrcs", ["track_id"])
    op.execute("""
        INSERT INTO track_apart (low_id, high_id)
        SELECT DISTINCT LEAST(p.subject_id, (p.to_json->>'keep')::int), GREATEST(p.subject_id, (p.to_json->>'keep')::int)
        FROM tidy_proposals p
        WHERE p.kind = 'double' AND p.state = 'rejected'
          AND EXISTS (SELECT 1 FROM tracks WHERE id = p.subject_id)
          AND EXISTS (SELECT 1 FROM tracks WHERE id = (p.to_json->>'keep')::int)
        ON CONFLICT DO NOTHING""")


def downgrade() -> None:
    op.drop_index("ix_track_isrcs_track_id", table_name="track_isrcs")
    op.drop_table("track_isrcs")
    op.drop_table("track_apart")
