"""What «Наведение порядка» did by itself and a person looked over and found right («Проверить выборочно»:
«Верно») — `tidy_proposals.checked_at`.

Revision ID: 30a000000023
Revises: 30a000000022
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = '30a000000023'
down_revision: Union[str, None] = '30a000000022'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("tidy_proposals", sa.Column("checked_at", sa.DateTime))


def downgrade() -> None:
    op.drop_column("tidy_proposals", "checked_at")
