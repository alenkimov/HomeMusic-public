"""Store verified catalog corrections with their evidence."""

import sqlalchemy as sa
from alembic import op

revision = "30a000000037"
down_revision = "30a000000036"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "catalog_corrections",
        sa.Column("ref", sa.String(128), primary_key=True),
        sa.Column("field", sa.String(32), primary_key=True),
        sa.Column("before", sa.Text(), nullable=False),
        sa.Column("value", sa.Text(), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("source", sa.String(32), nullable=False),
        sa.Column("url", sa.Text(), nullable=False),
        sa.Column("audio_ref", sa.String(128)),
        sa.Column("original_date", sa.String(10)),
        sa.Column("by", sa.String(12), nullable=False),
        sa.Column("active", sa.Boolean(), server_default=sa.true(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("catalog_corrections")
