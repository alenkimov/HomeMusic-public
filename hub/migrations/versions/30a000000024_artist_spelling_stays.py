"""Of two spellings of one artist, the one written as their songs are stays (`scan._artists`): «Земфира», not the
«Zemfira» with more tracks. The open questions of joining two artists found by the rules before asked it the other way
round: dropped while open (nothing was decided of them), found again by the next look-through.

Revision ID: 30a000000024
Revises: 30a000000023
"""
from typing import Sequence, Union

from alembic import op

revision: str = '30a000000024'
down_revision: Union[str, None] = '30a000000023'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute("DELETE FROM tidy_proposals WHERE kind = 'artist' AND state = 'open' AND by = 'rule'")


def downgrade() -> None:
    pass  # found again by the look-through either way
