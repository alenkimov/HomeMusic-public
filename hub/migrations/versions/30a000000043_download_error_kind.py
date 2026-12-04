"""What a download's error is, for the page to tell by (not its words): `download_items.error_kind`. The errors kept
are told by the words they were written in until now."""

import sqlalchemy as sa
from alembic import op

revision = "30a000000043"
down_revision = "30a000000042"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("download_items", sa.Column("error_kind", sa.String(32)))
    op.execute("""UPDATE download_items SET error_kind = CASE
        WHEN error = 'Не найдено ни в одном источнике' THEN 'not_found'
        WHEN error LIKE 'Нет записи в каталоге%' THEN 'no_catalog_record'
        WHEN error LIKE 'Файл не подошёл%' THEN 'rejected'
        WHEN error LIKE 'Ни один кандидат не подошёл%' THEN 'none_fit' END
        WHERE error IS NOT NULL""")


def downgrade() -> None:
    op.drop_column("download_items", "error_kind")
