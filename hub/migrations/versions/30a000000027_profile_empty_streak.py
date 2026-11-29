"""An empty artist profile is looked at again ever later: how many lookings in a row found it empty.

Revision ID: 30a000000027
Revises: 30a000000026
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = '30a000000027'
down_revision: Union[str, None] = '30a000000026'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("artist_profile_checks", sa.Column("empty_streak", sa.Integer(), nullable=False, server_default="0"))
    op.execute("UPDATE artist_profile_checks SET empty_streak = 1 WHERE releases = 0")


def downgrade() -> None:
    op.drop_column("artist_profile_checks", "empty_streak")
