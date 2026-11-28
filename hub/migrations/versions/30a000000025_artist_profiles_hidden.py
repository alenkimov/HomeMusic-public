"""Artist profiles of the catalogs kept out of the search: the empty ones (no releases of their own, as last looked —
`artist_profile_checks`) by themselves, any by hand (`hidden_artist_profiles`).

Revision ID: 30a000000025
Revises: 30a000000024
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = '30a000000025'
down_revision: Union[str, None] = '30a000000024'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "artist_profile_checks",
        sa.Column("ref", sa.String(64), primary_key=True),
        sa.Column("releases", sa.Integer(), nullable=False),
        sa.Column("checked_at", sa.DateTime(), nullable=False),
    )
    op.create_table(
        "hidden_artist_profiles",
        sa.Column("ref", sa.String(64), primary_key=True),
        sa.Column("name", sa.String(512), nullable=False),
        sa.Column("picture_url", sa.String(1024)),
        sa.Column("hidden_by", sa.Integer(), sa.ForeignKey("users.id", ondelete="SET NULL")),
        sa.Column("hidden_at", sa.DateTime(), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("hidden_artist_profiles")
    op.drop_table("artist_profile_checks")
