"""Restore missing performer links from the exact catalog recording.

Revision ID: 30a000000032
Revises: 30a000000031
"""
from alembic import op

revision = "30a000000032"
down_revision = "30a000000031"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("LOCK TABLE track_artists IN SHARE ROW EXCLUSIVE MODE")
    op.execute("""
        WITH recordings AS MATERIALIZED (
            SELECT id, catalog
            FROM tracks t
            WHERE t.renamed_at IS NULL
              AND (t.isrc IS NULL OR nullif(t.catalog->>'isrc', '') IS NULL
                   OR upper(t.isrc) = upper(t.catalog->>'isrc'))
              AND (t.catalog->>'ref' = t.ref OR EXISTS (
                    SELECT FROM track_catalog_refs r
                    WHERE r.track_id = t.id AND r.ref = t.catalog->>'ref'))
              AND CASE WHEN jsonb_typeof(t.catalog->'artists') = 'array'
                        AND jsonb_typeof(t.catalog->'artist_refs') = 'array'
                       THEN jsonb_array_length(t.catalog->'artist_refs') > 1
                        AND jsonb_array_length(t.catalog->'artist_refs') = jsonb_array_length(t.catalog->'artists')
                       ELSE false END
        ), catalog_credits AS MATERIALIZED (
            SELECT t.id AS track_id, coalesce(a.merged_into_id, a.id) AS artist_id, min(c.ord) AS ord
            FROM recordings t
            CROSS JOIN LATERAL jsonb_array_elements_text(t.catalog->'artist_refs')
                WITH ORDINALITY AS c(ref, ord)
            JOIN artist_refs r ON r.ref = c.ref
            JOIN artists a ON a.id = r.artist_id
            WHERE nullif(btrim(t.catalog->'artists'->>(c.ord::int - 1)), '') IS NOT NULL
            GROUP BY t.id, coalesce(a.merged_into_id, a.id)
        ), positions AS (
            SELECT ta.track_id, max(ta.position) AS last_position,
                   bool_or(c.artist_id IS NOT NULL) AS shares_credit
            FROM track_artists ta
            JOIN recordings t ON t.id = ta.track_id
            LEFT JOIN catalog_credits c ON c.track_id = ta.track_id AND c.artist_id = ta.artist_id
            GROUP BY ta.track_id
        ), added AS (
            INSERT INTO track_artists (track_id, position, artist_id)
            SELECT c.track_id, (coalesce(p.last_position, -1) + row_number() OVER (
                       PARTITION BY c.track_id ORDER BY c.ord, c.artist_id))::int, c.artist_id
            FROM catalog_credits c LEFT JOIN positions p USING (track_id)
            WHERE coalesce(p.shares_credit, true) AND NOT EXISTS (
                SELECT FROM track_artists ta WHERE ta.track_id = c.track_id AND ta.artist_id = c.artist_id)
            RETURNING track_id
        )
        UPDATE track_cards SET dirty = true, gen = gen + 1
        WHERE track_id IN (SELECT track_id FROM added)
    """)


def downgrade() -> None:
    pass
