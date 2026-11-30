"""Recover performer links from exact import records that were folded into library tracks.

Revision ID: 30a000000033
Revises: 30a000000032
"""
from alembic import op

revision = "30a000000033"
down_revision = "30a000000032"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("LOCK TABLE track_artists IN SHARE ROW EXCLUSIVE MODE")
    op.execute("""
        WITH recordings AS MATERIALIZED (
            SELECT i.id, t.id AS track_id, i.raw_json->'catalog' AS catalog
            FROM import_items i JOIN tracks t ON t.id = i.track_id
            WHERE i.match IN ('exact', 'owned')
              AND t.renamed_at IS NULL
              AND i.raw_json->'catalog'->>'ref' = i.ref
              AND (t.isrc IS NULL OR nullif(i.raw_json->'catalog'->>'isrc', '') IS NULL
                   OR upper(t.isrc) = upper(i.raw_json->'catalog'->>'isrc'))
              AND (t.ref = i.ref OR EXISTS (
                    SELECT FROM track_catalog_refs r WHERE r.track_id = t.id AND r.ref = i.ref))
              AND CASE WHEN jsonb_typeof(i.raw_json->'catalog'->'artists') = 'array'
                        AND jsonb_typeof(i.raw_json->'catalog'->'artist_refs') = 'array'
                       THEN jsonb_array_length(i.raw_json->'catalog'->'artist_refs') > 1
                        AND jsonb_array_length(i.raw_json->'catalog'->'artists')
                            = jsonb_array_length(i.raw_json->'catalog'->'artist_refs')
                       ELSE false END
        ), import_credits AS MATERIALIZED (
            SELECT t.id, t.track_id, coalesce(a.merged_into_id, a.id) AS artist_id, c.ord
            FROM recordings t
            CROSS JOIN LATERAL jsonb_array_elements_text(t.catalog->'artist_refs') WITH ORDINALITY c(ref, ord)
            JOIN artist_refs r ON r.ref = c.ref
            JOIN artists a ON a.id = r.artist_id
            WHERE nullif(btrim(t.catalog->'artists'->>(c.ord::int - 1)), '') IS NOT NULL
        ), shared AS (
            SELECT DISTINCT c.id
            FROM import_credits c JOIN track_artists ta ON ta.track_id = c.track_id AND ta.artist_id = c.artist_id
        ), missing AS (
            SELECT c.track_id, c.artist_id, min(c.ord) AS ord
            FROM import_credits c JOIN shared s ON s.id = c.id
            WHERE NOT EXISTS (
                SELECT FROM track_artists ta WHERE ta.track_id = c.track_id AND ta.artist_id = c.artist_id)
            GROUP BY c.track_id, c.artist_id
        ), added AS (
            INSERT INTO track_artists (track_id, position, artist_id)
            SELECT m.track_id, ((SELECT max(ta.position) FROM track_artists ta WHERE ta.track_id = m.track_id)
                       + row_number() OVER (PARTITION BY m.track_id ORDER BY m.ord, m.artist_id))::int, m.artist_id
            FROM missing m
            RETURNING track_id
        )
        UPDATE track_cards SET dirty = true, gen = gen + 1
        WHERE track_id IN (SELECT track_id FROM added)
    """)


def downgrade() -> None:
    pass
