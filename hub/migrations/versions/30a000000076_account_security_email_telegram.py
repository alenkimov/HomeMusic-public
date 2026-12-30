"""Add email_codes purpose/user_id and auth_challenges payload JSONB."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "30a000000076"
down_revision = "30a000000075"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "email_codes",
        sa.Column("purpose", sa.String(length=24), nullable=False, server_default="register"),
    )
    op.add_column("email_codes", sa.Column("user_id", sa.Integer(), nullable=True))
    op.create_foreign_key(
        "fk_email_codes_user_id_users",
        "email_codes",
        "users",
        ["user_id"],
        ["id"],
        ondelete="CASCADE",
    )
    op.create_index("ix_email_codes_user_id", "email_codes", ["user_id"])

    op.add_column(
        "auth_challenges",
        sa.Column(
            "payload",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
    )


def downgrade() -> None:
    op.drop_column("auth_challenges", "payload")

    op.drop_index("ix_email_codes_user_id", table_name="email_codes")
    op.drop_constraint("fk_email_codes_user_id_users", "email_codes", type_="foreignkey")
    op.drop_column("email_codes", "user_id")
    op.drop_column("email_codes", "purpose")
