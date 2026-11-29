"""A track's version as its name says it, where no word of a version says so (told by the AI or a person).

Revision ID: 30a000000031
Revises: 30a000000030
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = '30a000000031'
down_revision: Union[str, None] = '30a000000030'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("tracks", sa.Column("version", sa.String(200)))


def downgrade() -> None:
    op.drop_column("tracks", "version")
