"""What a listener does: plays, likes and dislikes, the history, the sync with Navidrome."""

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
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, utcnow


class PlayEvent(Base):
    """One listening event of a user: start/skip/finish of a track, ♥, «Не нравится». From the app,
    the PWA's own player, or Navidrome's scrobble history (`client` "navidrome")."""

    __tablename__ = "play_events"
    __table_args__ = (
        UniqueConstraint("user_id", "event_id", name="uq_play_events_user_event"),
        Index("ix_play_events_user_ts", "user_id", "ts"),
        Index("ix_play_events_user_kind_ts", "user_id", "kind", "ts", "id"),
        Index("ix_play_events_song", "nd_song_id"),
        Index("ix_play_events_user_target_ts", "user_id", "target_type", "ts", "id"),
        Index("ix_play_events_playback", "user_id", "device_id", "playback_id"),
        Index("ix_play_events_user_launch", "user_id", "launch_id"),
        Index("ix_play_events_track", "track_id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    event_id: Mapped[str] = mapped_column(String(64))  # the client's id: a resent event is not stored twice
    ts: Mapped[datetime] = mapped_column(DateTime)  # UTC
    kind: Mapped[str] = mapped_column(String(16))  # start/skip/finish/like/unlike/dislike/undislike
    ref: Mapped[str | None] = mapped_column(String(64))  # catalog track
    nd_song_id: Mapped[str | None] = mapped_column(String(64))  # Navidrome song
    # the Hub's track the event is about (`app.plays.attach_tracks`): `ref` and `nd_song_id` are what the client
    # called it then — a song's id changes with its file, the track stays. None: a catalog track the Hub never kept
    track_id: Mapped[int | None] = mapped_column(ForeignKey("tracks.id", ondelete="SET NULL"))
    target_type: Mapped[str] = mapped_column(String(16), default="track", server_default="track")
    nd_album_id: Mapped[str | None] = mapped_column(String(64), index=True)
    nd_artist_id: Mapped[str | None] = mapped_column(String(64), index=True)
    target_data: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    reverts_event_id: Mapped[str | None] = mapped_column(String(64))
    mirror_pending: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    playback_id: Mapped[str | None] = mapped_column(String(64))
    device_id: Mapped[str | None] = mapped_column(String(64))
    listened_ms: Mapped[int | None] = mapped_column()
    track_metadata: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    superseded_scrobble: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    position_s: Mapped[float | None] = mapped_column(Float)
    duration_s: Mapped[float | None] = mapped_column(Float)
    context: Mapped[str | None] = mapped_column(String(128))  # mix:<id>, wave:<session>, album, playlist, search...
    # the page the list was started on ("/playlist/12"), when the player says it: «История» names the list by it
    page: Mapped[str | None] = mapped_column(String(128))
    client: Mapped[str] = mapped_column(String(32))  # app/<version>, pwa, navidrome
    received_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    # analytics: every event of one launched list shares `launch_id` ("wave:<sid>" for a wave);
    # `launch_origin` — where it was launched. The taste profile never reads them.
    launch_id: Mapped[str | None] = mapped_column(String(64))
    launch_origin: Mapped[str | None] = mapped_column(String(32))


class FavoriteSubject(Base):
    """Verified aliases and metadata, never the user's favorite state."""

    __tablename__ = "favorite_subjects"
    __table_args__ = (UniqueConstraint("target_type", "canonical_key", name="uq_favorite_subject_key"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    target_type: Mapped[str] = mapped_column(String(16))
    canonical_key: Mapped[str] = mapped_column(String(128))
    ref: Mapped[str | None] = mapped_column(String(64), index=True)
    nd_id: Mapped[str | None] = mapped_column(String(64), index=True)
    aliases: Mapped[list[Any]] = mapped_column(JSONB, default=list)
    data: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    enriched_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class Dislike(Base):
    """«Не нравится»: a track (`ref` and/or `nd_song_id`) or an artist (`artist_ref`) the user doesn't want to hear."""

    __tablename__ = "dislikes"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    ref: Mapped[str | None] = mapped_column(String(64))
    nd_song_id: Mapped[str | None] = mapped_column(String(64))
    artist_ref: Mapped[str | None] = mapped_column(String(64))
    artist: Mapped[str | None] = mapped_column(String(512))  # for showing the list
    title: Mapped[str | None] = mapped_column(String(512))
    source: Mapped[str] = mapped_column(String(16))  # app/pwa/yandex_import
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class NavidromeSync(Base):
    """How far the Hub has read a user's Navidrome scrobble history (`app.plays.import_scrobbles`)."""

    __tablename__ = "navidrome_sync"

    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    last_scrobble_id: Mapped[int] = mapped_column(Integer, default=0)
    synced_at: Mapped[datetime | None] = mapped_column(DateTime)
    favorites_synced_at: Mapped[datetime | None] = mapped_column(DateTime)
    favorites_bootstrapped_at: Mapped[datetime | None] = mapped_column(DateTime)


class ListenHistory(Base):
    """A listen brought in from another service's history («Статистика», app/stats.py): Spotify's «Extended streaming
    history». It is only counted — mixes and the taste profile never read it. `key` names the track: "sp:<id>" or
    "t:<artist|title>"; which library track it is, is told anew every time (a track downloaded later is found)."""

    __tablename__ = "listen_history"
    __table_args__ = (
        UniqueConstraint("user_id", "ts", "key", name="uq_listen_history"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    ts: Mapped[datetime] = mapped_column(DateTime)  # UTC, when the listen ended
    ms: Mapped[int] = mapped_column(Integer)  # listened
    key: Mapped[str] = mapped_column(String(200))
    spotify_id: Mapped[str | None] = mapped_column(String(32))
    title: Mapped[str] = mapped_column(String(512))
    artist: Mapped[str] = mapped_column(String(512))
    album: Mapped[str | None] = mapped_column(String(512))
    source: Mapped[str] = mapped_column(String(16), default="spotify")
