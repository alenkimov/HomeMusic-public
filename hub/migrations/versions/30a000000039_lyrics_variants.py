"""Keep source lyric snapshots, derived texts and translations of each text."""

import hashlib
import json

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "30a000000039"
down_revision = "30a000000038"
branch_labels = None
depends_on = None


def _saved_text(row):
    return "\n".join(str(line.get("text") or "") for line in row["lines_json"]) if row["lines_json"] else row["plain"] or ""


def _backfill(variants):
    con = op.get_bind()
    changes = {row["subject_id"]: row for row in con.execute(sa.text("""
        SELECT DISTINCT ON (subject_id) subject_id, id, undo_json, to_json, show_json, kind, by
        FROM tidy_proposals
        WHERE state = 'accepted' AND kind IN ('lyrics', 'uncensor') AND undo_json ? 'after'
        ORDER BY subject_id, decided_at DESC NULLS LAST, id DESC
    """)).mappings()}

    def save(row, source, kind, lines, plain, parent=None, details=None):
        digest = hashlib.sha256(json.dumps([kind, lines, plain, parent, details], ensure_ascii=False,
                                           sort_keys=True).encode()).hexdigest()
        return con.scalar(variants.insert().values(track_id=row["track_id"], source=source, kind=kind, digest=digest,
                                                    lines_json=lines, plain=plain, parent_id=parent, details=details,
                                                    created_at=row["fetched_at"]).returning(variants.c.id))

    rows = con.execute(sa.text("SELECT track_id, source, kind, lines_json, plain, fetched_at FROM lyrics WHERE kind <> 'none'")).mappings()
    for row in rows:
        source = row["source"] or "library"
        parent = details = None
        if change := changes.get(row["track_id"]):
            undo = change["undo_json"]
            if undo.get("after") == hashlib.sha1(_saved_text(row).encode()).hexdigest()[:16]:
                lines, plain = undo.get("lines"), undo.get("plain")
                if lines or plain:
                    old_kind = ("word" if any(line.get("words") for line in lines) else "synced") if lines else "plain"
                    parent = save(row, source, old_kind, lines, plain)
                    source = "hub"
                    details = {"proposal_id": change["id"], "kind": change["kind"], "by": change["by"],
                               "patch": change["to_json"], "evidence": change["show_json"].get("evidence", [])}
        ident = save(row, source, row["kind"], row["lines_json"], row["plain"], parent, details)
        con.execute(sa.text("UPDATE lyrics SET variant_id = :variant, source = :source WHERE track_id = :track"),
                    {"variant": ident, "source": source, "track": row["track_id"]})


def upgrade():
    variants = op.create_table(
        "lyrics_variants",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("track_id", sa.Integer(), sa.ForeignKey("tracks.id", ondelete="CASCADE"), nullable=False),
        sa.Column("source", sa.String(16), nullable=False),
        sa.Column("kind", sa.String(8), nullable=False),
        sa.Column("digest", sa.String(64), nullable=False),
        sa.Column("lines_json", postgresql.JSONB()),
        sa.Column("plain", sa.Text()),
        sa.Column("parent_id", sa.Integer(), sa.ForeignKey("lyrics_variants.id", ondelete="SET NULL")),
        sa.Column("details", postgresql.JSONB()),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.UniqueConstraint("track_id", "source", "digest", name="uq_lyrics_variant_content"),
    )
    op.add_column("lyrics", sa.Column("variant_id", sa.Integer()))
    op.create_foreign_key("fk_lyrics_variant", "lyrics", "lyrics_variants", ["variant_id"], ["id"], ondelete="SET NULL")
    op.create_index("ix_lyrics_variant_id", "lyrics", ["variant_id"])
    op.create_table(
        "lyrics_source_reads",
        sa.Column("track_id", sa.Integer(), sa.ForeignKey("tracks.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("source", sa.String(16), primary_key=True),
        sa.Column("query_key", sa.String(64), nullable=False),
        sa.Column("variant_id", sa.Integer(), sa.ForeignKey("lyrics_variants.id", ondelete="SET NULL")),
        sa.Column("status", sa.String(12), nullable=False),
        sa.Column("checked_at", sa.DateTime(), nullable=False),
    )
    _backfill(variants)
    op.execute("UPDATE lyrics_translations SET source_sig = 'unknown' WHERE source_sig IS NULL")
    op.alter_column("lyrics_translations", "source_sig", nullable=False)
    op.drop_constraint("lyrics_translations_pkey", "lyrics_translations", type_="primary")
    op.create_primary_key("lyrics_translations_pkey", "lyrics_translations", ["track_id", "lang", "source_sig"])


def downgrade():
    op.execute("""
        DELETE FROM lyrics_translations
        WHERE (track_id, lang, source_sig) IN (
            SELECT track_id, lang, source_sig FROM (
                SELECT track_id, lang, source_sig,
                       row_number() OVER (PARTITION BY track_id, lang ORDER BY updated_at DESC, source_sig) AS position
                FROM lyrics_translations
            ) ranked WHERE position > 1
        )
    """)
    op.drop_constraint("lyrics_translations_pkey", "lyrics_translations", type_="primary")
    op.create_primary_key("lyrics_translations_pkey", "lyrics_translations", ["track_id", "lang"])
    op.alter_column("lyrics_translations", "source_sig", nullable=True)
    op.execute("UPDATE lyrics_translations SET source_sig = NULL WHERE source_sig = 'unknown'")
    op.execute("""
        UPDATE lyrics l SET source = coalesce(base.source, 'library')
        FROM lyrics_variants v LEFT JOIN lyrics_variants base ON base.id = v.parent_id
        WHERE l.variant_id = v.id AND l.source = 'hub'
    """)
    op.drop_index("ix_lyrics_variant_id", table_name="lyrics")
    op.drop_constraint("fk_lyrics_variant", "lyrics", type_="foreignkey")
    op.drop_column("lyrics", "variant_id")
    op.drop_table("lyrics_source_reads")
    op.drop_table("lyrics_variants")
