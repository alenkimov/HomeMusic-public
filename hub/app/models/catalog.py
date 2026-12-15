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
    column,
    event,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.matching.normalize import normalize_title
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
    is_clean_edition: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default="false")
    album_json: Mapped[dict[str, Any] | None] = mapped_column(JSONB)


class CatalogReleaseRef(Base):
    __tablename__ = "catalog_release_refs"
    __table_args__ = (
        Index("ix_catalog_release_refs_has_tracks", "release_id", postgresql_where=column("has_tracks").is_(True)),
        Index("ix_catalog_release_refs_solo_key", "title_key", "release_day", postgresql_where=column("is_solo").is_(True)),
    )

    ref: Mapped[str] = mapped_column(String(128), primary_key=True)
    release_id: Mapped[int] = mapped_column(ForeignKey("catalog_releases.id", ondelete="CASCADE"), index=True)
    album_json: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    title_key: Mapped[str | None] = mapped_column(String(256))
    release_day: Mapped[str | None] = mapped_column(String(10))
    is_solo: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    has_tracks: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")


def release_ref_meta(raw: dict[str, object] | None) -> tuple[str | None, str | None, bool, bool]:
    """Derive indexed solo/tracklist fields from `CatalogReleaseRef.album_json`."""
    if not isinstance(raw, dict):
        return None, None, False, False
    title = str(raw.get("title") or "").strip()
    tkey = normalize_title(title).text[:256] if title else None
    day = str(raw.get("release_date") or "")[:10]
    valid_day = day if len(day) == 10 and not day.endswith("-01-01") else None
    artists_raw = raw.get("artists")
    artist_count = len(artists_raw) if isinstance(artists_raw, list) else 0
    is_solo = bool(tkey and valid_day and artist_count <= 1)
    tracks_raw = raw.get("tracks")
    nb_raw = raw.get("nb_tracks")
    nb = nb_raw if isinstance(nb_raw, int) else None
    has_tracks = isinstance(tracks_raw, list) and bool(tracks_raw) and (nb is None or len(tracks_raw) == nb)
    return tkey or None, valid_day, is_solo, has_tracks


@event.listens_for(CatalogReleaseRef, "before_insert")
@event.listens_for(CatalogReleaseRef, "before_update")
def _sync_catalog_release_ref_meta(_mapper: object, _connection: object, target: CatalogReleaseRef) -> None:
    target.title_key, target.release_day, target.is_solo, target.has_tracks = release_ref_meta(target.album_json)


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


class CatalogCleanIsrc(Base):
    """ISRC known to belong to an official Clean/Censored edition of a recording."""

    __tablename__ = "catalog_clean_isrcs"

    isrc: Mapped[str] = mapped_column(String(16), primary_key=True)
    explicit_isrc: Mapped[str | None] = mapped_column(String(16), index=True)
    release_id: Mapped[int | None] = mapped_column(ForeignKey("catalog_releases.id", ondelete="SET NULL"), index=True)
    clean_ref: Mapped[str | None] = mapped_column(String(128))
    explicit_ref: Mapped[str | None] = mapped_column(String(128))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
