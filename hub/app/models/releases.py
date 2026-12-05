"""New releases of the artists a user follows."""

from __future__ import annotations

from datetime import date, datetime
from typing import Any

from sqlalchemy import (
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, utcnow


class ArtistRelease(Base):
    """A release of an artist the user follows (♥ on the artist's page) — the «Релизы» feed, app/releases.py."""

    __tablename__ = "artist_releases"
    __table_args__ = (
        UniqueConstraint("user_id", "album_ref", name="uq_artist_releases"),
        Index("ix_artist_releases_user_date", "user_id", "release_date"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    artist_ref: Mapped[str] = mapped_column(String(64))  # the followed artist it was found at
    artist: Mapped[str] = mapped_column(String(512))
    album_ref: Mapped[str] = mapped_column(String(64))
    title: Mapped[str] = mapped_column(String(512))
    record_type: Mapped[str] = mapped_column(String(16), default="album")  # album | single | ep | compilation
    release_date: Mapped[date] = mapped_column(Date)
    cover_url: Mapped[str | None] = mapped_column(String(512))
    nb_tracks: Mapped[int | None] = mapped_column(Integer)
    found_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    seen_at: Mapped[datetime | None] = mapped_column(DateTime)  # the user has opened the feed since
    # its tracks as the catalog gave them (`CatalogTrack`); None: not asked for yet
    tracks_json: Mapped[list[dict[str, Any]] | None] = mapped_column(JSONB(none_as_null=True))


class ArtistReleaseExclusion(Base):
    """A release the catalog files under an artist that is a namesake's (app/catalog/namesakes.py): for the whole
    server. What it was is kept with it, to show it where it can be brought back."""

    __tablename__ = "artist_release_exclusions"
    __table_args__ = (UniqueConstraint("artist_ref", "album_ref", name="uq_artist_release_exclusions"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    artist_ref: Mapped[str] = mapped_column(String(64))
    artist: Mapped[str] = mapped_column(String(512))
    album_ref: Mapped[str] = mapped_column(String(64))
    title: Mapped[str] = mapped_column(String(512))
    record_type: Mapped[str | None] = mapped_column(String(16))
    year: Mapped[int | None] = mapped_column(Integer)
    cover_url: Mapped[str | None] = mapped_column(String(512))
    created_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class ArtistReleaseCheck(Base):
    """When the releases of a followed artist were last looked up."""

    __tablename__ = "artist_release_checks"
    __table_args__ = (UniqueConstraint("user_id", "artist_ref", name="uq_artist_release_checks"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    artist_ref: Mapped[str] = mapped_column(String(64))
    checked_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    # the latest thing they released, however long ago: «Подписки» says it beside the artist
    last_release_date: Mapped[date | None] = mapped_column(Date)
    last_release_title: Mapped[str | None] = mapped_column(String(512))
    picture_url: Mapped[str | None] = mapped_column(String(512))  # the artist's photo, as the catalog gave it
