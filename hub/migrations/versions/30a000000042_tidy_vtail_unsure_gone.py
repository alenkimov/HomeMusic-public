"""A tail of a name the AI was not sure is a version is no question: it stays a part of the name. The 200 asked of a
person so — nearly all of them «не версия» or «неясно» by the AI's own word — are dropped."""

from alembic import op

revision = "30a000000042"
down_revision = "30a000000041"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("DELETE FROM tidy_proposals WHERE state = 'open' AND kind = 'vtail' AND NOT sure")


def downgrade() -> None:
    pass  # not asked again: the AI was not sure of them
