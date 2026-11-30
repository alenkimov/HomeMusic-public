"""Drop the unused search frequency counter."""

import sqlalchemy as sa
from alembic import op

revision = "30a000000034"
down_revision = "30a000000033"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.drop_column("search_history", "times")


def downgrade() -> None:
    op.add_column("search_history", sa.Column("times", sa.Integer(), server_default="1", nullable=False))
