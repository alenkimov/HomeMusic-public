"""The clues of a twin case carry their weights (`app.identity.clues`): the open cases are found again with them.

A case's question does not change with its clues — its key is the two artists — so the look-through would leave the
cases found before as they were. They are dropped while open (nothing was decided of them) and found anew at the
next look-through; the decided ones stay in the journal as they were decided.

Revision ID: 30a000000018
Revises: 30a000000017
"""
from typing import Sequence, Union

from alembic import op

revision: str = '30a000000018'
down_revision: Union[str, None] = '30a000000017'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute("DELETE FROM tidy_proposals WHERE kind = 'twin' AND state = 'open'")


def downgrade() -> None:
    pass  # found again by the look-through either way
