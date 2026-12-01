"""Keep catalog editions linked to the album chosen in the Hub."""

import sqlalchemy as sa
from alembic import op

revision = "30a000000035"
down_revision = "30a000000034"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("catalog_releases", sa.Column("edition_of_id", sa.Integer(), nullable=True))
    op.create_foreign_key("fk_catalog_releases_edition_of", "catalog_releases", "catalog_releases",
                          ["edition_of_id"], ["id"], ondelete="SET NULL")
    op.create_index("ix_catalog_releases_edition_of_id", "catalog_releases", ["edition_of_id"])


def downgrade() -> None:
    op.drop_index("ix_catalog_releases_edition_of_id", table_name="catalog_releases")
    op.drop_constraint("fk_catalog_releases_edition_of", "catalog_releases", type_="foreignkey")
    op.drop_column("catalog_releases", "edition_of_id")
