"""Prune orphaned Deezer-only catalog releases on artists that have clean catalog profiles (Spotify/Apple/Yandex/MB).

Preserves:
- any release linked to a library album (`album_id IS NOT NULL`);
- any release referenced by `favorite_subjects` or `library_marks`;
- any release shared with another catalog (`sp:`, `am:`, `ym:`, `mb:`, `lib:`);
- any release belonging to an artist whose only catalog profile is Deezer.
"""

from __future__ import annotations

from alembic import op

revision = "30a000000065"
down_revision = "30a000000064"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        WITH dz_only AS (
            SELECT cr.id
            FROM catalog_releases cr
            WHERE cr.album_id IS NULL
              AND EXISTS (SELECT 1 FROM catalog_release_refs r WHERE r.release_id = cr.id AND r.ref LIKE 'dz:%')
              AND NOT EXISTS (SELECT 1 FROM catalog_release_refs r WHERE r.release_id = cr.id AND r.ref NOT LIKE 'dz:%')
              AND NOT EXISTS (
                  SELECT 1 FROM favorite_subjects fs
                  JOIN catalog_release_refs r ON r.release_id = cr.id
                  WHERE fs.ref = r.ref OR fs.ref = ('release:' || cr.id::text)
              )
              AND NOT EXISTS (
                  SELECT 1 FROM library_marks lm
                  JOIN catalog_release_refs r ON r.release_id = cr.id
                  WHERE lm.path = ('/album/' || r.ref) OR lm.path = ('/album/' || cr.id::text)
              )
              AND NOT EXISTS (
                  SELECT 1 FROM artist_catalog_releases acr
                  JOIN catalog_release_refs r ON r.release_id = cr.id AND acr.release_ref = r.ref
                  JOIN artist_refs ar ON ar.ref = acr.profile_ref
                  WHERE NOT EXISTS (
                      SELECT 1 FROM artist_refs clean
                      WHERE clean.artist_id = ar.artist_id
                        AND split_part(clean.ref, ':', 1) IN ('sp', 'am', 'ym', 'mb')
                  )
              )
        )
        DELETE FROM catalog_releases cr
        USING dz_only
        WHERE cr.id = dz_only.id
        """
    )
    # Also remove redundant dz:* artist_catalog_releases links on artists that have clean catalog profiles
    op.execute(
        """
        DELETE FROM artist_catalog_releases acr
        USING artist_refs ar
        WHERE acr.profile_ref = ar.ref
          AND acr.profile_ref LIKE 'dz:%'
          AND EXISTS (
              SELECT 1 FROM artist_refs clean
              WHERE clean.artist_id = ar.artist_id
                AND split_part(clean.ref, ':', 1) IN ('sp', 'am', 'ym', 'mb')
          )
        """
    )


def downgrade() -> None:
    # Data cleanup is irreversible; discographies can always be re-fetched if needed.
    pass
