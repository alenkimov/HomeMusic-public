"""«Наведение порядка» without the fuse and without «Проверить выборочно»: what is trusted to be done by itself is
done, and what goes wrong is taken back from the journal."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "30a000000040"
down_revision = "30a000000039"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.drop_column("tidy_runs", "fused")
    op.drop_column("tidy_proposals", "checked_at")
    op.execute("UPDATE app_settings SET value_json = value_json - 'fuse' WHERE key = 'tidy_trust'")


def downgrade() -> None:
    op.add_column("tidy_proposals", sa.Column("checked_at", sa.DateTime))
    op.add_column("tidy_runs", sa.Column("fused", postgresql.JSONB, nullable=False, server_default="{}"))
