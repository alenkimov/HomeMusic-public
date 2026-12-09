"""Replace `edits` and `track_file_events` with unified `library_events` audit log."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "30a000000054"
down_revision = "30a000000053"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "library_events",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("entity_type", sa.String(8), nullable=False),
        sa.Column("entity_id", sa.Integer(), nullable=False),
        sa.Column("at", sa.DateTime(), nullable=False, server_default=sa.text("now()")),
        sa.Column("category", sa.String(16), nullable=False),
        sa.Column("kind", sa.String(32), nullable=False),
        sa.Column("actor_kind", sa.String(16), nullable=False, server_default="system"),
        sa.Column("actor_user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("actor_label", sa.String(80), nullable=True),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.Column("diff_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("meta_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("ref_type", sa.String(24), nullable=True),
        sa.Column("ref_id", sa.Integer(), nullable=True),
        sa.Column("batch_id", sa.String(36), nullable=True),
        sa.Column("merged_from_id", sa.Integer(), nullable=True),
        sa.Column("file_id", sa.Integer(), sa.ForeignKey("track_files.id", ondelete="SET NULL"), nullable=True),
        sa.Column("trash_path", sa.String(2048), nullable=True),
        sa.Column("star_from", sa.String(64), nullable=True),
        sa.Column("download_item_id", sa.Integer(), sa.ForeignKey("download_items.id", ondelete="SET NULL"), nullable=True),
    )
    op.create_index("ix_library_events_entity_at", "library_events", ["entity_type", "entity_id", "at", "id"])
    op.create_index("ix_library_events_entity_cat", "library_events", ["entity_type", "entity_id", "category", "at"])
    op.create_index("ix_library_events_file_id", "library_events", ["file_id"], postgresql_where=sa.text("file_id IS NOT NULL"))
    op.create_index("ix_library_events_star_from", "library_events", ["id"], postgresql_where=sa.text("star_from IS NOT NULL"))
    op.create_index("ix_library_events_download_item_id", "library_events", ["download_item_id"],
                    postgresql_where=sa.text("download_item_id IS NOT NULL"))

    # 1. Migrate track_file_events preserving exact IDs so upgrades.was_event_id and tidy undo JSON stay valid.
    op.execute("""
        INSERT INTO library_events (
            id, entity_type, entity_id, at, category, kind,
            actor_kind, actor_user_id, actor_label, reason,
            diff_json, meta_json, ref_type, ref_id,
            file_id, trash_path, star_from, download_item_id
        )
        SELECT
            tfe.id,
            'track',
            tfe.track_id,
            tfe.at,
            'file',
            'file.' || tfe.kind,
            CASE
                WHEN tfe.user_id IS NOT NULL THEN 'user'
                WHEN tfe.why IN ('upgrade', 'double') THEN 'rule'
                ELSE 'system'
            END,
            tfe.user_id,
            CASE tfe.why
                WHEN 'download' THEN 'Загрузка'
                WHEN 'upload' THEN 'Загрузка файла'
                WHEN 'picked' THEN 'Выбор файла'
                WHEN 'upgrade' THEN 'Автоулучшение'
                WHEN 'double' THEN 'Наведение порядка'
                WHEN 'missing' THEN 'Проверка диска'
                WHEN 'revert' THEN 'Откат'
                ELSE NULL
            END,
            NULL,
            '{}'::jsonb,
            jsonb_build_object('file', COALESCE(tfe.file, '{}'::jsonb), 'why', COALESCE(tfe.why, '')),
            CASE WHEN tfe.download_item_id IS NOT NULL THEN 'download_item' ELSE NULL END,
            tfe.download_item_id,
            tfe.file_id,
            tfe.trash_path,
            tfe.star_from,
            tfe.download_item_id
        FROM track_file_events tfe
    """)

    op.execute("""
        SELECT setval(
            pg_get_serial_sequence('library_events', 'id'),
            COALESCE((SELECT MAX(id) FROM library_events), 0) + 1,
            false
        )
    """)

    # Re-point upgrades.was_event_id FK from track_file_events to library_events.
    op.drop_constraint("upgrades_was_event_id_fkey", "upgrades", type_="foreignkey")
    op.create_foreign_key(
        "upgrades_was_event_id_fkey",
        "upgrades",
        "library_events",
        ["was_event_id"],
        ["id"],
        ondelete="SET NULL",
    )

    # 2. Migrate edits into library_events, enriching with matching accepted/reverted tidy_proposals where present.
    op.execute("""
        INSERT INTO library_events (
            entity_type, entity_id, at, category, kind,
            actor_kind, actor_user_id, actor_label, reason,
            diff_json, meta_json, ref_type, ref_id
        )
        SELECT
            e.target_type,
            e.target_id,
            e.created_at,
            CASE
                WHEN e.changes_json ? 'merged' THEN 'merge'
                WHEN e.changes_json ?| ARRAY['cover', 'photo', 'banner'] THEN 'cover'
                WHEN e.changes_json ?| ARRAY['album_id', 'version_of', 'version_label', 'different_song_from'] THEN 'link'
                WHEN e.changes_json ?| ARRAY['tags', 'tags_added', 'tags_removed'] THEN 'tags'
                ELSE 'meta'
            END,
            CASE
                WHEN e.changes_json ? 'merged' THEN e.target_type || '.merged'
                WHEN e.changes_json ? 'photo' THEN 'photo.changed'
                WHEN e.changes_json ? 'banner' THEN 'banner.changed'
                WHEN e.changes_json ? 'cover' THEN 'cover.changed'
                WHEN e.changes_json ? 'album_id' THEN 'album.assigned'
                WHEN e.changes_json ? 'version_of' THEN 'version.linked'
                WHEN e.changes_json ? 'different_song_from' THEN 'version.unlinked'
                WHEN e.changes_json ? 'version_label' THEN 'version.labeled'
                WHEN e.changes_json ? 'main' AND e.target_type = 'artist' THEN 'artist.renamed'
                WHEN e.changes_json ? 'name' AND e.target_type = 'artist' THEN 'artist.alias_added'
                ELSE 'meta.edited'
            END,
            CASE
                WHEN p.id IS NOT NULL AND p.auto THEN CASE WHEN p.by = 'ai' THEN 'ai' ELSE 'rule' END
                WHEN e.user_id IS NOT NULL THEN 'user'
                ELSE 'system'
            END,
            CASE
                WHEN p.id IS NOT NULL AND p.auto THEN NULL
                ELSE e.user_id
            END,
            CASE
                WHEN p.id IS NOT NULL AND p.auto AND p.by = 'ai' THEN 'ИИ · Наведение порядка'
                WHEN p.id IS NOT NULL AND p.auto THEN 'Правило · Наведение порядка'
                ELSE NULL
            END,
            p.why,
            e.changes_json,
            CASE
                WHEN p.id IS NOT NULL AND NOT p.auto THEN jsonb_build_object('via', 'tidy:' || p.by)
                ELSE '{}'::jsonb
            END,
            CASE WHEN p.id IS NOT NULL THEN 'tidy_proposal' ELSE NULL END,
            p.id
        FROM edits e
        LEFT JOIN LATERAL (
            SELECT tp.id, tp.by, tp.auto, tp.why
            FROM tidy_proposals tp
            WHERE tp.subject_type = e.target_type
              AND tp.subject_id = e.target_id
              AND tp.state IN ('accepted', 'reverted')
              AND tp.decided_at IS NOT NULL
              AND tp.decided_at BETWEEN e.created_at - interval '5 seconds' AND e.created_at + interval '5 seconds'
            ORDER BY abs(extract(epoch FROM (tp.decided_at - e.created_at)))
            LIMIT 1
        ) p ON TRUE
    """)

    # 3. Backfill birth events for existing tracks, albums, and artists.
    op.execute("""
        INSERT INTO library_events (
            entity_type, entity_id, at, category, kind,
            actor_kind, actor_user_id, actor_label, reason,
            meta_json, ref_type, ref_id
        )
        SELECT
            'track',
            t.id,
            t.created_at,
            'birth',
            'track.created',
            CASE
                WHEN imp.id IS NOT NULL THEN 'system'
                WHEN up.id IS NOT NULL THEN 'user'
                WHEN t.created_by IS NOT NULL THEN 'user'
                ELSE 'system'
            END,
            CASE
                WHEN imp.id IS NOT NULL THEN NULL
                WHEN up.id IS NOT NULL THEN up.user_id
                ELSE t.created_by
            END,
            CASE
                WHEN imp.source = 'spotify' THEN 'Импорт Spotify'
                WHEN imp.source = 'yandex' THEN 'Импорт Яндекс Музыки'
                WHEN imp.source = 'vk' THEN 'Импорт ВКонтакте'
                WHEN imp.id IS NOT NULL THEN 'Импорт'
                WHEN up.id IS NOT NULL THEN 'Загрузка файла'
                WHEN t.created_by IS NOT NULL THEN NULL
                ELSE 'Скан библиотеки'
            END,
            CASE
                WHEN imp.id IS NOT NULL THEN 'Импортирован из ' || COALESCE(imp.source, 'внешнего сервиса')
                WHEN up.id IS NOT NULL THEN 'Загружен пользователем'
                ELSE NULL
            END,
            jsonb_build_object('artist', t.artist, 'title', t.title),
            CASE
                WHEN imp.id IS NOT NULL THEN 'import'
                WHEN up.id IS NOT NULL THEN 'upload'
                ELSE NULL
            END,
            COALESCE(imp.id, up.id)
        FROM tracks t
        LEFT JOIN LATERAL (
            SELECT i.id, i.source
            FROM import_items ii
            JOIN imports i ON i.id = ii.import_id
            WHERE ii.track_id = t.id
            ORDER BY ii.id ASC
            LIMIT 1
        ) imp ON TRUE
        LEFT JOIN LATERAL (
            SELECT u.id, u.user_id
            FROM uploads u
            WHERE u.track_id = t.id
            ORDER BY u.id ASC
            LIMIT 1
        ) up ON TRUE
    """)

    op.execute("""
        INSERT INTO library_events (
            entity_type, entity_id, at, category, kind,
            actor_kind, actor_user_id, actor_label, meta_json
        )
        SELECT
            'album',
            a.id,
            a.created_at,
            'birth',
            'album.created',
            CASE WHEN a.created_by IS NOT NULL THEN 'user' ELSE 'system' END,
            a.created_by,
            CASE WHEN a.created_by IS NULL THEN 'Скан библиотеки' ELSE NULL END,
            jsonb_build_object('title', a.title, 'album_artist', a.album_artist)
        FROM albums a
    """)

    op.execute("""
        INSERT INTO library_events (
            entity_type, entity_id, at, category, kind,
            actor_kind, actor_label, meta_json
        )
        SELECT
            'artist',
            ar.id,
            ar.created_at,
            'birth',
            'artist.created',
            'system',
            'Библиотека',
            jsonb_build_object('name', ar.name)
        FROM artists ar
        WHERE ar.merged_into_id IS NULL
    """)

    # 4. Backfill lyrics events from stored lyrics_variants.
    op.execute("""
        INSERT INTO library_events (
            entity_type, entity_id, at, category, kind,
            actor_kind, actor_label, diff_json, meta_json, ref_type, ref_id
        )
        SELECT
            'track',
            lv.track_id,
            lv.created_at,
            'lyrics',
            'lyrics.updated',
            CASE
                WHEN lv.source IN ('whisper', 'aligned') THEN 'ai'
                WHEN lv.source = 'hub' THEN 'user'
                ELSE 'system'
            END,
            CASE
                WHEN lv.source = 'whisper' THEN 'Whisper'
                WHEN lv.source = 'aligned' THEN 'Meta MMS Aligner'
                WHEN lv.source = 'hub' THEN NULL
                ELSE lv.source
            END,
            jsonb_build_object('lyrics_kind', jsonb_build_array(NULL, lv.kind)),
            jsonb_build_object('source', lv.source, 'kind', lv.kind),
            'lyrics_variant',
            lv.id
        FROM lyrics_variants lv
    """)

    # 5. Drop legacy duplicated tables.
    op.drop_table("edits")
    op.drop_table("track_file_events")


def downgrade() -> None:
    raise NotImplementedError("Downgrade from unified library_events is not supported")
