"""The open questions of censored words in lyrics are asked anew: a word the mask alone tells, a censored word a
source puts in a bare mask, and the AI's choice among the censored words that fit are sure now (and a bare «beep»
is a word of the song). The look-through finds them again where they still hold."""

from alembic import op

revision = "30a000000041"
down_revision = "30a000000040"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("DELETE FROM tidy_proposals WHERE state = 'open' AND kind = 'uncensor'")


def downgrade() -> None:
    pass  # found again by the look-through
