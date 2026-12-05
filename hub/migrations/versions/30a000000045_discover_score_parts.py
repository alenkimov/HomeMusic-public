"""The songs of «Открытия» kept the artist's fans where a mix keeps the parts of a song's score
(`features_json.score_parts`): the parts are not known for them, so they have none, as the songs of old mixes."""

from alembic import op

revision = "30a000000045"
down_revision = "30a000000044"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("UPDATE mix_items SET features_json = features_json - 'score_parts' "
               "WHERE features_json -> 'score_parts' ? 'fans'")


def downgrade() -> None:
    pass  # the fans were in the mix's own stats all along (`stats.fans`)
