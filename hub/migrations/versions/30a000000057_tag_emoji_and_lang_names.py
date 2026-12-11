"""Add `tags.emoji` (unique per user), capitalize language tag names, and attach country flag emojis."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "30a000000057"
down_revision = "30a000000056"
branch_labels = None
depends_on = None

_LANG_UPDATES: tuple[tuple[str, str, str | None], ...] = (
    ("ja", "Японский", "🇯🇵"),
    ("en", "Английский", "🇬🇧"),
    ("ru", "Русский", "🇷🇺"),
    ("uk", "Украинский", "🇺🇦"),
    ("ko", "Корейский", "🇰🇷"),
    ("zh", "Китайский", "🇨🇳"),
    ("instrumental", "Без слов", None),
)


def upgrade() -> None:
    op.add_column("tags", sa.Column("emoji", sa.String(length=16), nullable=True))
    op.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_tags_user_emoji "
        "ON tags (user_id, replace(replace(emoji, chr(65039), ''), chr(65038), '')) "
        "WHERE user_id IS NOT NULL AND emoji IS NOT NULL"
    )
    conn = op.get_bind()
    for code, name, emoji in _LANG_UPDATES:
        conn.execute(
            sa.text(
                'UPDATE tags SET name = :name, emoji = :emoji '
                'WHERE "group" = \'lang\' AND user_id IS NULL AND code = :code'
            ),
            {"code": code, "name": name, "emoji": emoji},
        )


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS uq_tags_user_emoji")
    op.drop_column("tags", "emoji")
