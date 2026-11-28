"""One recording in two tracks is sure wherever the two lie: joining them loses nothing of the listener's and is
taken back (`tracks.join`). The open doubles found before as «perhaps» (in different albums) are sure now, and done
by the next look-through where «Доверие» lets it.

Revision ID: 30a000000020
Revises: 30a000000019
"""
from typing import Sequence, Union

from alembic import op

revision: str = '30a000000020'
down_revision: Union[str, None] = '30a000000019'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute("UPDATE tidy_proposals SET sure = true WHERE kind = 'double' AND state = 'open' AND NOT sure")


def downgrade() -> None:
    pass  # which of them were «perhaps» is not kept: they stay sure
