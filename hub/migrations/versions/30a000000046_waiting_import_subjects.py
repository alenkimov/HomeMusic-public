"""The albums and artists a transfer liked that Navidrome did not know then wait as subjects with no Navidrome id,
as a transfer leaves them now (`apply.star_albums_artists`): the ♥ sync ties them once they come
(`enrich_pending_subjects`), and nothing else looks for them."""

from alembic import op

revision = "30a000000046"
down_revision = "30a000000045"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        INSERT INTO favorite_subjects (target_type, canonical_key, ref, nd_id, aliases, data, enriched_at)
        SELECT DISTINCT ON (x.typ, x.ref) x.typ, 'ref:' || x.ref, x.ref, NULL, jsonb_build_array('ref:' || x.ref),
               x.data, now() AT TIME ZONE 'UTC'
        FROM (
            SELECT CASE c.kind WHEN 'albums' THEN 'album' ELSE 'artist' END AS typ, i.ref, i.id,
                   CASE c.kind WHEN 'artists' THEN jsonb_build_object('name', coalesce(i.raw_json ->> 'name', ''))
                        ELSE jsonb_strip_nulls(jsonb_build_object('name', i.raw_json ->> 'name',
                                                                  'title', i.raw_json ->> 'title',
                                                                  'artist', i.raw_json ->> 'artist')) END AS data
            FROM import_items i JOIN import_collections c ON c.id = i.collection_id
            WHERE c.selected AND c.kind IN ('albums', 'artists') AND i.ref IS NOT NULL
        ) x
        WHERE NOT EXISTS (SELECT 1 FROM favorite_subjects f WHERE f.target_type = x.typ AND f.aliases ? ('ref:' || x.ref))
        ORDER BY x.typ, x.ref, x.id
        ON CONFLICT (target_type, canonical_key) DO NOTHING""")


def downgrade() -> None:
    pass  # a waiting subject says only what the transfer said: it may stay
