"""«Наведение порядка» asks no more what nobody can answer, and its fuse looks at what people took back.

Dropped, while open (nothing was decided of them): the AI's Cyrillic names it was not sure of («неясно, как
исполнитель пишет имя сам»), the AI's pairs of alike artists it was not sure of («мало данных»), the AI's lines of
texts no other source told about (sung lines all: «Канализационный люк — моя дверь»), the censored words «put back»
as the same mask («(beep)» → «(beep)»). The Cyrillic names done by themselves and put back to be looked at are a
person's questions: not sure, not of a look-through. The fuse is a share of what was taken back now: 10 per cent.

Revision ID: 30a000000026
Revises: 30a000000025
"""
from typing import Sequence, Union

from alembic import op

revision: str = '30a000000026'
down_revision: Union[str, None] = '30a000000025'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute("DELETE FROM tidy_proposals WHERE state = 'open' AND kind = 'cyrillic' AND by = 'ai' AND NOT auto")
    op.execute("UPDATE tidy_proposals SET auto = false, sure = false, run_id = NULL "
               "WHERE state = 'open' AND kind = 'cyrillic' AND by = 'ai' AND auto")
    op.execute("DELETE FROM tidy_proposals WHERE state = 'open' AND kind = 'artist' AND by = 'ai' "
               "AND why NOT LIKE '%Но в каталоге это два разных профиля'")
    op.execute("DELETE FROM tidy_proposals WHERE state = 'open' AND kind = 'lyrics' AND by = 'ai'")
    op.execute("DELETE FROM tidy_proposals p WHERE state = 'open' AND kind = 'uncensor' AND NOT EXISTS ("
               "SELECT 1 FROM jsonb_array_elements(p.show_json -> 'pairs') x WHERE x ->> 'was' <> x ->> 'to')")
    op.execute("UPDATE app_settings SET value_json = jsonb_set(value_json, '{fuse}', '10') "
               "WHERE key = 'tidy_trust'")


def downgrade() -> None:
    pass  # what was dropped is found again by the look-through where it still holds
