"""Transfers from music services: an import, its collections and their items."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import (
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, utcnow


class Import(Base):
    """Moving a user's collection over from a music service (Yandex Music now; Spotify, YouTube Music later)."""

    __tablename__ = "imports"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    source: Mapped[str] = mapped_column(String(16))  # yandex
    method: Mapped[str] = mapped_column(String(16))  # device/token/profile
    # auth/fetching/preview/running/paused/done/failed/cancelled
    status: Mapped[str] = mapped_column(String(16), default="fetching")
    mode: Mapped[str] = mapped_column(String(16), default="economy")  # economy/full
    account: Mapped[str | None] = mapped_column(String(256))  # login or profile shown to the user
    connection_id: Mapped[int | None] = mapped_column(
        ForeignKey("integration_connections.id", ondelete="SET NULL"), index=True)
    keep_token: Mapped[bool] = mapped_column(Boolean, default=False)  # kept after the import for «Обновить»
    auth_json: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)  # sign-in in progress (device code)
    options_json: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)  # download_albums...
    error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)
    started_at: Mapped[datetime | None] = mapped_column(DateTime)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime)


class ImportCollection(Base):
    """«Мне нравится», a playlist, liked albums / artists, dislikes of an import."""

    __tablename__ = "import_collections"

    id: Mapped[int] = mapped_column(primary_key=True)
    import_id: Mapped[int] = mapped_column(ForeignKey("imports.id", ondelete="CASCADE"), index=True)
    kind: Mapped[str] = mapped_column(String(16))  # likes/playlist/albums/artists/dislikes
    external_id: Mapped[str] = mapped_column(String(128))
    title: Mapped[str] = mapped_column(String(512))
    position: Mapped[int] = mapped_column(Integer, default=0)
    selected: Mapped[bool] = mapped_column(Boolean, default=True)
    cover_url: Mapped[str | None] = mapped_column(String(1024))
    # a playlist of the service: the Hub's playlist made of it, and the track ids it has already been given
    playlist_id: Mapped[int | None] = mapped_column(ForeignKey("playlists.id", ondelete="SET NULL"), index=True)
    given: Mapped[list[Any]] = mapped_column(JSONB, default=list)


class ImportItem(Base):
    """A track (or an album / artist) of an import collection, in the service's order."""

    __tablename__ = "import_items"
    __table_args__ = (Index("ix_import_items_ref", "ref"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    import_id: Mapped[int] = mapped_column(ForeignKey("imports.id", ondelete="CASCADE"), index=True)
    collection_id: Mapped[int] = mapped_column(ForeignKey("import_collections.id", ondelete="CASCADE"), index=True)
    position: Mapped[int] = mapped_column(Integer, default=0)
    external_id: Mapped[str] = mapped_column(String(128))
    raw_json: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)  # artist, title, album, duration_s...
    ref: Mapped[str | None] = mapped_column(String(64))  # catalog track / album / artist
    match: Mapped[str | None] = mapped_column(String(16))  # owned/exact/probable/not_found
    score: Mapped[float | None] = mapped_column(Float)
    # pending/waiting/queued/done/failed/not_found/skipped
    status: Mapped[str] = mapped_column(String(16), default="pending", index=True)
    track_id: Mapped[int | None] = mapped_column(ForeignKey("tracks.id", ondelete="SET NULL"), index=True)
    download_item_id: Mapped[int | None] = mapped_column(ForeignKey("download_items.id", ondelete="SET NULL"),
                                                         index=True)


class SourceMap(Base):
    """What an id of a music service turned out to be in the catalog: shared by every import of every user."""

    __tablename__ = "source_map"

    source: Mapped[str] = mapped_column(String(16), primary_key=True)  # yandex
    kind: Mapped[str] = mapped_column(String(16), primary_key=True)  # track/album/artist
    external_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    ref: Mapped[str | None] = mapped_column(String(64))
    match: Mapped[str] = mapped_column(String(16))  # exact/probable/not_found
    score: Mapped[float | None] = mapped_column(Float)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)
