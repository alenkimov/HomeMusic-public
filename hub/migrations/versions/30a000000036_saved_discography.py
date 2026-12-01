"""Persist discovered artist releases independently of the catalog cache."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "30a000000036"
down_revision = "30a000000035"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("artists", sa.Column("discography_refresh_after", sa.DateTime()))
    op.add_column("catalog_release_refs", sa.Column("album_json", postgresql.JSONB()))
    op.create_table(
        "artist_catalog_releases",
        sa.Column("profile_ref", sa.String(64), sa.ForeignKey("artist_refs.ref", ondelete="CASCADE"), primary_key=True),
        sa.Column("release_ref", sa.String(128), sa.ForeignKey("catalog_release_refs.ref", ondelete="CASCADE"), primary_key=True),
        sa.Column("seen_at", sa.DateTime(), nullable=False),
        sa.Column("listed", sa.Boolean(), server_default=sa.true(), nullable=False),
    )
    op.create_index("ix_artist_catalog_releases_release_ref", "artist_catalog_releases", ["release_ref"])
    op.execute("""
        CREATE TEMP TABLE saved_discography_seed ON COMMIT DROP AS
        SELECT ar.ref AS profile, item AS album, timezone('UTC', now()) AS seen_at
        FROM artist_refs ar
        CROSS JOIN LATERAL jsonb_array_elements(
            CASE WHEN jsonb_typeof(ar.page_json->'albums')='array' THEN ar.page_json->'albums' ELSE '[]' END
        ) item
        UNION ALL
        SELECT ar.ref, item, cc.fetched_at
        FROM artist_refs ar
        JOIN catalog_cache cc ON cc.key = 'sp:discography:' || split_part(ar.ref, ':', 2)
        CROSS JOIN LATERAL jsonb_array_elements(
            CASE WHEN jsonb_typeof(cc.payload_json->'v'->'albums')='array'
                 THEN cc.payload_json->'v'->'albums' ELSE '[]' END
        ) item
        WHERE ar.ref LIKE 'sp:%'
        UNION ALL
        SELECT ar.ref, r.album_json, timezone('UTC', now())
        FROM catalog_releases r JOIN artist_refs ar ON ar.ref=r.album_json->>'artist_ref'
        UNION ALL
        SELECT ar.ref, m.album_json, timezone('UTC', now())
        FROM catalog_release_matches m JOIN artist_refs ar ON ar.ref=m.album_json->>'artist_ref'
    """)
    op.execute("""
        DELETE FROM saved_discography_seed
        WHERE album->>'ref' IS NULL OR length(album->>'ref') > 128 OR album->>'title' IS NULL
          OR album->>'source' IS DISTINCT FROM split_part(profile, ':', 1)
    """)
    op.execute("""
        CREATE TEMP TABLE saved_discography_releases ON COMMIT DROP AS
        WITH in_scope AS (
            SELECT album->>'ref' AS ref FROM saved_discography_seed
            UNION SELECT ref FROM catalog_release_refs WHERE ref NOT LIKE 'lib:%'
        ), payloads AS (
            SELECT album, 1 AS priority FROM saved_discography_seed
            UNION ALL SELECT album_json, 2 FROM catalog_release_matches
            UNION ALL SELECT album_json, 3 FROM catalog_releases
            UNION ALL SELECT payload_json->'v', 4 FROM catalog_cache WHERE key LIKE '%:album:%'
        )
        SELECT DISTINCT ON (sc.ref) sc.ref, p.album
        FROM in_scope sc JOIN payloads p ON p.album->>'ref'=sc.ref
        ORDER BY sc.ref,
                 CASE WHEN jsonb_typeof(p.album->'tracks')='array' THEN jsonb_array_length(p.album->'tracks') ELSE -1 END DESC,
                 p.priority DESC
    """)
    op.execute("""
        WITH anchors AS (
            SELECT m.group_ref, min(r.release_id) AS id
            FROM catalog_release_matches m JOIN catalog_release_refs r ON r.ref=m.ref
            GROUP BY m.group_ref HAVING count(DISTINCT r.release_id)=1
        ), missing AS MATERIALIZED (
            SELECT d.ref, d.album, coalesce(m.group_ref, d.ref) AS group_ref, a.id AS anchored
            FROM saved_discography_releases d
            LEFT JOIN catalog_release_matches m ON m.ref=d.ref
            LEFT JOIN anchors a ON a.group_ref=m.group_ref
            WHERE NOT EXISTS (SELECT 1 FROM catalog_release_refs r WHERE r.ref=d.ref)
        ), picked AS (
            SELECT DISTINCT ON (group_ref) group_ref, album
            FROM missing WHERE anchored IS NULL
            ORDER BY group_ref, (ref=group_ref) DESC, ref
        ), allocated AS MATERIALIZED (
            SELECT group_ref, album, nextval(pg_get_serial_sequence('catalog_releases', 'id')) AS id FROM picked
        ), created AS (
            INSERT INTO catalog_releases (id, album_json) SELECT id, album FROM allocated RETURNING id
        )
        INSERT INTO catalog_release_refs (ref, release_id, album_json)
        SELECT m.ref, coalesce(m.anchored, c.id), m.album
        FROM missing m LEFT JOIN allocated a ON a.group_ref=m.group_ref LEFT JOIN created c ON c.id=a.id
    """)
    op.execute("""
        UPDATE catalog_release_refs r SET album_json=d.album
        FROM saved_discography_releases d WHERE r.ref=d.ref AND r.album_json IS NULL
    """)
    op.execute("""
        INSERT INTO artist_catalog_releases (profile_ref, release_ref, seen_at)
        SELECT profile, album->>'ref', max(seen_at)
        FROM saved_discography_seed d JOIN catalog_release_refs r ON r.ref=d.album->>'ref'
        GROUP BY profile, album->>'ref'
        ON CONFLICT DO NOTHING
    """)


def downgrade() -> None:
    op.drop_table("artist_catalog_releases")
    op.drop_column("catalog_release_refs", "album_json")
    op.drop_column("artists", "discography_refresh_after")
