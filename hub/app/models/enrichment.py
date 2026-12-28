"""Taste exclusions and cached external song enrichment (Genius facts and music videos)."""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Integer, String, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, utcnow


class TasteExclusion(Base):
    """A track or playlist excluded from a user's taste profile, mixes, and listening statistics."""

    __tablename__ = "taste_exclusions"
    __table_args__ = (UniqueConstraint("user_id", "target_key", name="uq_taste_exclusions_user_target"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    target_type: Mapped[str] = mapped_column(String(16))
    target_key: Mapped[str] = mapped_column(String(160))
    track_id: Mapped[int | None] = mapped_column(ForeignKey("tracks.id", ondelete="CASCADE"), nullable=True, index=True)
    playlist_id: Mapped[int | None] = mapped_column(ForeignKey("playlists.id", ondelete="CASCADE"), nullable=True, index=True)
    ref: Mapped[str | None] = mapped_column(String(128), nullable=True)
    nd_song_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    title: Mapped[str | None] = mapped_column(String(512), nullable=True)
    artist: Mapped[str | None] = mapped_column(String(512), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class SongFactsCache(Base):
    """Cached Genius song annotations and optional Russian translation."""

    __tablename__ = "song_facts_cache"

    lookup_key: Mapped[str] = mapped_column(String(256), primary_key=True)
    track_id: Mapped[int | None] = mapped_column(ForeignKey("tracks.id", ondelete="SET NULL"), nullable=True, index=True)
    status: Mapped[str] = mapped_column(String(16))
    genius_song_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    genius_url: Mapped[str | None] = mapped_column(String(512), nullable=True)
    source_lang: Mapped[str | None] = mapped_column(String(16), nullable=True)
    payload_json: Mapped[dict[str, object]] = mapped_column(JSONB, default=dict)
    ru_json: Mapped[dict[str, object] | None] = mapped_column(JSONB, nullable=True)
    translated_model: Mapped[str | None] = mapped_column(String(120), nullable=True)
    fetched_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class MusicVideoCache(Base):
    """Cached YouTube music video match for a track."""

    __tablename__ = "music_video_cache"

    lookup_key: Mapped[str] = mapped_column(String(256), primary_key=True)
    track_id: Mapped[int | None] = mapped_column(ForeignKey("tracks.id", ondelete="SET NULL"), nullable=True, index=True)
    status: Mapped[str] = mapped_column(String(16))
    youtube_id: Mapped[str | None] = mapped_column(String(24), nullable=True, index=True)
    title: Mapped[str | None] = mapped_column(String(512), nullable=True)
    channel: Mapped[str | None] = mapped_column(String(256), nullable=True)
    duration_s: Mapped[int | None] = mapped_column(Integer, nullable=True)
    thumbnail_url: Mapped[str | None] = mapped_column(String(1024), nullable=True)
    source: Mapped[str | None] = mapped_column(String(32), nullable=True)
    fetched_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
