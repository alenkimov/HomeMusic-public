"""Track which LLM model and prompt version produced each lyrics translation."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "30a000000055"
down_revision = "30a000000054"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("lyrics_translations", sa.Column("model", sa.String(120), nullable=True))
    op.add_column(
        "lyrics_translations",
        sa.Column("prompt_ver", sa.Integer(), nullable=False, server_default="1"),
    )


def downgrade() -> None:
    op.drop_column("lyrics_translations", "prompt_ver")
    op.drop_column("lyrics_translations", "model")
