"""Files coming in: downloads, uploads, better copies of a file."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import (
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    LargeBinary,
    String,
    Text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, validates

from app.models.base import Base, utcnow


class DownloadBatch(Base):
    __tablename__ = "download_batches"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    origin: Mapped[str] = mapped_column(String(16))  # search/catalog/assistant
    title: Mapped[str | None] = mapped_column(String(512))
    target_playlist_id: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


ITEM_STATUSES = (
    "queued", "searching", "downloading", "tagging", "importing", "done", "failed", "needs_review", "cancelled",
)


class DownloadItem(Base):
    __tablename__ = "download_items"

    id: Mapped[int] = mapped_column(primary_key=True)
    batch_id: Mapped[int] = mapped_column(ForeignKey("download_batches.id", ondelete="CASCADE"), index=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    query_json: Mapped[dict[str, Any]] = mapped_column(JSONB)  # TrackQuery + catalog refs (deezer ids, album info)
    status: Mapped[str] = mapped_column(String(16), default="queued", index=True)
    progress: Mapped[float] = mapped_column(Float, default=0)
    provider: Mapped[str | None] = mapped_column(String(32))
    chosen_candidate_json: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    search_sources_json: Mapped[dict[str, str] | None] = mapped_column(JSONB)
    candidates_json: Mapped[list[Any]] = mapped_column(JSONB, default=list)
    # the journal: its steps in order ({t, kind: info/ok/warn/bad, text, cand?}) — `jobs.downloads.step`
    log_json: Mapped[list[Any]] = mapped_column(JSONB, default=list, server_default="[]")
    error: Mapped[str | None] = mapped_column(Text)
    # what the error is, for the page to tell by (not its words): `ERROR_KINDS`; none — whatever the words say
    error_kind: Mapped[str | None] = mapped_column(String(32))
    warnings: Mapped[list[str]] = mapped_column(JSONB, default=list)
    track_id: Mapped[int | None] = mapped_column(ForeignKey("tracks.id", ondelete="SET NULL"), index=True)
    # the transfer it was made for (the Hub's own download, not shown among the user's): its counts are read by it
    import_id: Mapped[int | None] = mapped_column(ForeignKey("imports.id", ondelete="SET NULL"), index=True)
    force: Mapped[bool] = mapped_column(Boolean, default=False)  # explicit re-download (new file next to locked one)
    # taken off the «Загрузки» list by the user; the row stays: a playlist's order, an import and a mix lean on it
    hidden: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)

    @validates("error")
    def _error_said(self, _key: str, value: str | None) -> str | None:
        """Other words of an error are another error: its kind is told anew with them, or there is none."""
        if value != self.error:
            self.error_kind = None
        return value


class Upload(Base):
    __tablename__ = "uploads"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    staging_path: Mapped[str] = mapped_column(String(1024))  # relative to staging/
    orig_name: Mapped[str] = mapped_column(String(512))
    size: Mapped[int] = mapped_column(Integer, default=0)
    probed_tags_json: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    status: Mapped[str] = mapped_column(String(16), default="uploaded")  # uploaded/imported/failed/discarded
    error: Mapped[str | None] = mapped_column(Text)
    track_id: Mapped[int | None] = mapped_column(ForeignKey("tracks.id", ondelete="SET NULL"), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    # the picture of its sound and its length: by them it is told to be a recording the library has
    chroma: Mapped[bytes | None] = mapped_column(LargeBinary, deferred=True)
    duration_s: Mapped[float | None] = mapped_column(Float)


class Upgrade(Base):
    """A better file looked for in the place of a weak one (app/library/upgrade.py). `state`: queued — waiting its
    turn; searching — being looked for; found — a file is kept aside (`staged_path`) for the listener to say;
    replaced — it took the old file's place; none — nothing better (`note`: why); kept — the listener declined."""

    __tablename__ = "upgrades"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    track_id: Mapped[int] = mapped_column(ForeignKey("tracks.id", ondelete="CASCADE"), index=True)
    item_id: Mapped[int | None] = mapped_column(ForeignKey("download_items.id", ondelete="SET NULL"), index=True)
    state: Mapped[str] = mapped_column(String(16), default="queued")
    # what is looked for: "better" — a better file of the track; "identify" — whether the track is the catalog's
    # record `meta_json` (a download's meta of it), told by the sound of that record's file
    kind: Mapped[str] = mapped_column(String(16), default="better")
    meta_json: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    staged_path: Mapped[str | None] = mapped_column(String(1024))  # relative to staging/
    codec: Mapped[str | None] = mapped_column(String(16))  # of the file found
    bitrate_kbps: Mapped[int | None] = mapped_column(Integer)
    likeness: Mapped[float | None] = mapped_column(Float)  # how alike the two files sound, 0…1
    provider: Mapped[str | None] = mapped_column(String(32))
    source_url: Mapped[str | None] = mapped_column(String(2048))
    note: Mapped[str | None] = mapped_column(Text)
    was_codec: Mapped[str | None] = mapped_column(String(16))  # of the file it had
    was_kbps: Mapped[int | None] = mapped_column(Integer)
    # that file gone to the trash folder (`LibraryEvent` «file.trashed»): heard beside the new one, and brought back
    # from there while it is kept
    was_event_id: Mapped[int | None] = mapped_column(ForeignKey("library_events.id", ondelete="SET NULL"), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)
