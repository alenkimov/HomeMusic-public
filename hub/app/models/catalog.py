"""What the catalogs said, kept: their releases, tied to the library, the corrections, the cache."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, utcnow


class CatalogReleaseMatch(Base):
    __tablename__ = "catalog_release_matches"

    ref: Mapped[str] = mapped_column(String(128), primary_key=True)
    group_ref: Mapped[str] = mapped_column(String(128), index=True)
    album_json: Mapped[dict[str, Any]] = mapped_column(JSONB)
    search_key: Mapped[str] = mapped_column(Text)


class CatalogRelease(Base):
    """A release with its own Hub ID, including releases without library files."""

    __tablename__ = "catalog_releases"

    id: Mapped[int] = mapped_column(primary_key=True)
    album_id: Mapped[int | None] = mapped_column(ForeignKey("albums.id", ondelete="SET NULL"), index=True)
    merged_into_id: Mapped[int | None] = mapped_column(ForeignKey("catalog_releases.id", ondelete="SET NULL", deferrable=True), index=True)
    edition_of_id: Mapped[int | None] = mapped_column(ForeignKey("catalog_releases.id", ondelete="SET NULL"), index=True)
    album_json: Mapped[dict[str, Any] | None] = mapped_column(JSONB)


class CatalogReleaseRef(Base):
    __tablename__ = "catalog_release_refs"

    ref: Mapped[str] = mapped_column(String(128), primary_key=True)
    release_id: Mapped[int] = mapped_column(ForeignKey("catalog_releases.id", ondelete="CASCADE"), index=True)
    album_json: Mapped[dict[str, Any] | None] = mapped_column(JSONB)


class CatalogReleaseTrackLink(Base):
    __tablename__ = "catalog_release_track_links"
    __table_args__ = (
        CheckConstraint("(relation = 'same' AND label IS NULL) OR (relation = 'version' AND label IS NOT NULL)",
                        name="ck_catalog_release_track_relation"),
        Index("ix_catalog_release_track_original", "album_track_ref", "relation"),
    )

    release_id: Mapped[int] = mapped_column(ForeignKey("catalog_releases.id", ondelete="CASCADE"), primary_key=True)
    track_ref: Mapped[str] = mapped_column(String(64), primary_key=True, index=True)
    album_track_ref: Mapped[str] = mapped_column(String(64))
    relation: Mapped[str] = mapped_column(String(8))
    label: Mapped[str | None] = mapped_column(String(64))


class ArtistCatalogRelease(Base):
    __tablename__ = "artist_catalog_releases"

    profile_ref: Mapped[str] = mapped_column(ForeignKey("artist_refs.ref", ondelete="CASCADE"), primary_key=True)
    release_ref: Mapped[str] = mapped_column(ForeignKey("catalog_release_refs.ref", ondelete="CASCADE"), primary_key=True,
                                            index=True)
    seen_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    listed: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true")


class CatalogCorrection(Base):
    __tablename__ = "catalog_corrections"
    ref: Mapped[str] = mapped_column(String(128), primary_key=True)
    field: Mapped[str] = mapped_column(String(32), primary_key=True)
    before: Mapped[str] = mapped_column(Text)
    value: Mapped[str] = mapped_column(Text)
    reason: Mapped[str] = mapped_column(Text)
    source: Mapped[str] = mapped_column(String(32))
    url: Mapped[str] = mapped_column(Text)
    audio_ref: Mapped[str | None] = mapped_column(String(128))
    original_date: Mapped[str | None] = mapped_column(String(10))
    by: Mapped[str] = mapped_column(String(12), default="rule")
    active: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class CatalogCache(Base):
    __tablename__ = "catalog_cache"

    key: Mapped[str] = mapped_column(String(512), primary_key=True)
    payload_json: Mapped[dict[str, Any]] = mapped_column(JSONB)
    fetched_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    ttl_s: Mapped[int] = mapped_column(Integer)
