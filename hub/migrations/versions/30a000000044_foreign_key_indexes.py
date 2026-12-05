"""Foreign keys a delete, a merge or a lookup goes through get an index; indexes another one already covers go.

Deleting or merging a track, a tag, a download, a lyrics variant read every row of the tables pointing at it
(`download_items.track_id`, `tags_removed.tag_id`, …). Who added or decided something (`*.created_by`,
`decided_by`, …) stays unindexed: users are few and never deleted in bulk, except `tracks.created_by` and
`albums.created_by`, which every non-admin's access check filters by. The dropped indexes are the leading
columns of a unique key or a wider index on the same table.
"""

from alembic import op

revision = "30a000000044"
down_revision = "30a000000043"
branch_labels = None
depends_on = None

ADDED = [
    ("albums", "created_by"),
    ("tracks", "created_by"),
    ("track_file_events", "download_item_id"),
    ("download_items", "track_id"),
    ("uploads", "track_id"),
    ("upgrades", "item_id"),
    ("upgrades", "was_event_id"),
    ("import_collections", "playlist_id"),
    ("import_items", "track_id"),
    ("mixes", "batch_id"),
    ("wave_sessions", "batch_id"),
    ("lyrics_variants", "parent_id"),
    ("lyrics_source_reads", "variant_id"),
    ("tags_removed", "tag_id"),
    ("artist_links", "high_id"),
    ("artist_apart", "high_id"),
    ("track_apart", "high_id"),
]

# index → (table, columns): what downgrade() puts back
DROPPED = {
    "ix_album_names_album_id": ("album_names", ["album_id"]),
    "ix_wave_sessions_user_id": ("wave_sessions", ["user_id"]),
    "ix_wave_items_session_id": ("wave_items", ["session_id"]),
    "ix_smart_sessions_user_id": ("smart_sessions", ["user_id"]),
    "ix_smart_items_session_id": ("smart_items", ["session_id"]),
    "ix_smart_hidden_user_id": ("smart_hidden", ["user_id"]),
    "ix_track_names_track_id": ("track_names", ["track_id"]),
    "ix_cover_variants_subject": ("cover_variants", ["subject_type", "subject_id"]),
    "ix_listen_history_user_ts": ("listen_history", ["user_id", "ts"]),
}


def upgrade() -> None:
    for table, column in ADDED:
        op.create_index(f"ix_{table}_{column}", table, [column])
    for name, (table, _) in DROPPED.items():
        op.drop_index(name, table_name=table)


def downgrade() -> None:
    for name, (table, columns) in DROPPED.items():
        op.create_index(name, table, columns)
    for table, column in ADDED:
        op.drop_index(f"ix_{table}_{column}", table_name=table)
