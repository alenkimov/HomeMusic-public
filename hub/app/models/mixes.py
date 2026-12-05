"""What the Hub picks for a listener: mixes, «Моя волна», smart shuffle, «Для вас», discoveries."""

from __future__ import annotations

from datetime import date, datetime
from typing import Any

from sqlalchemy import (
    Boolean,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, utcnow


class MixSettings(Base):
    """A user's «Микс дня» settings: mode, the hour of the build, the playlist, onboarding artists."""

    __tablename__ = "mix_settings"

    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    mode: Mapped[str] = mapped_column(String(16), default="normal")  # normal/favorites/discover
    mix_hour: Mapped[int] = mapped_column(Integer, default=5)  # local time (`Settings.timezone`)
    nd_playlist_id: Mapped[str | None] = mapped_column(String(64))  # «Микс дня» in Navidrome: one id for good
    # onboarding: [{ref, name}] the user picked on «Что вы слушаете?» (a new user without history)
    artists_json: Mapped[list[Any]] = mapped_column(JSONB, default=list)
    last_build_on: Mapped[date | None] = mapped_column(Date)  # local date of the last scheduled build attempt
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)


class Mix(Base):
    """One «Микс дня» of a user: lives until the next one. `kind` "weekly": an issue of «Открытия
    недели» kept the same way — its tracks downloaded quietly, its playlist in Navidrome, the unheard ones gone with
    the next issue."""

    __tablename__ = "mixes"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    title: Mapped[str] = mapped_column(String(256))
    description: Mapped[str] = mapped_column(Text, default="")
    mode: Mapped[str] = mapped_column(String(16))
    kind: Mapped[str] = mapped_column(String(16), default="daily", server_default="daily")  # daily/weekly
    nd_playlist_id: Mapped[str | None] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(16), default="active")  # active/closed
    batch_id: Mapped[int | None] = mapped_column(ForeignKey("download_batches.id", ondelete="SET NULL"), index=True)
    stats_json: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)  # generators, timings (the report)
    closed_at: Mapped[datetime | None] = mapped_column(DateTime)


class ForYouList(Base):
    """A list of «Для вас» as a playlist of Navidrome (`app/for_you.py`): one per user and list — "weekly" or a kind
    of `app.stats.AUTO`. `songs_json`: the songs it was last given."""

    __tablename__ = "for_you_lists"

    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    kind: Mapped[str] = mapped_column(String(16), primary_key=True)
    nd_playlist_id: Mapped[str | None] = mapped_column(String(64))
    songs_json: Mapped[list[Any]] = mapped_column(JSONB, default=list, server_default="[]")
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)


class MixItem(Base):
    """A song of a mix: one of the 50 (`state` "active") or the reserve that replaces one that did not download."""

    __tablename__ = "mix_items"
    __table_args__ = (Index("ix_mix_items_mix", "mix_id", "state", "position"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    mix_id: Mapped[int] = mapped_column(ForeignKey("mixes.id", ondelete="CASCADE"))
    position: Mapped[int] = mapped_column(Integer)  # order in the mix; the reserve after the 50, best first
    state: Mapped[str] = mapped_column(String(16), default="active")  # active/reserve/failed
    familiar: Mapped[bool] = mapped_column(Boolean, default=False)
    ref: Mapped[str | None] = mapped_column(String(64), index=True)  # catalog track
    nd_song_id: Mapped[str | None] = mapped_column(String(64), index=True)
    track_id: Mapped[int | None] = mapped_column(ForeignKey("tracks.id", ondelete="SET NULL"), index=True)
    generator: Mapped[str] = mapped_column(String(32))  # the strongest one: favorites/stash/ytm_radio/...
    score: Mapped[float] = mapped_column(Float, default=0)
    # the catalog track (`CatalogTrack`) and what scored it: generators, sim, popularity
    features_json: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    downloaded_for_mix: Mapped[bool] = mapped_column(Boolean, default=False)
    download_item_id: Mapped[int | None] = mapped_column(ForeignKey("download_items.id", ondelete="SET NULL"),
                                                         index=True)


class WaveSession(Base):
    """One «Моя волна» of a user: the endless stream the Hub picks 5 tracks at a time. `state_json` —
    the pool of candidates, what was handed out and played, the session's skips and likes (`app.mixes.wave`)."""

    __tablename__ = "wave_sessions"
    __table_args__ = (Index("ix_wave_sessions_user_created", "user_id", "created_at"),)

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    mode: Mapped[str] = mapped_column(String(16), default="normal")  # normal/favorites/discover, as a mix's
    seed_json: Mapped[dict[str, Any] | None] = mapped_column(JSONB)  # {ref|nd_song_id|artist_ref, title}: «по треку»
    batch_id: Mapped[int | None] = mapped_column(ForeignKey("download_batches.id", ondelete="SET NULL"), index=True)
    state_json: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    # analytics: where the wave was started, by what client, the raw request; a session the
    # app made again after a 404 names the old one (`origin` "restart"). Never read by the wave itself.
    origin: Mapped[str | None] = mapped_column(String(32))
    client: Mapped[str | None] = mapped_column(String(32))
    restart_of: Mapped[str | None] = mapped_column(String(32))
    taste_model: Mapped[str | None] = mapped_column(String(8))
    request_json: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    next_calls: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    # an old session's heavy state (pool, queue, played) was replaced by a summary: the row itself is kept
    cleared_at: Mapped[datetime | None] = mapped_column(DateTime)


class WaveItem(Base):
    """A track a wave handed out, once per session: analytics only, the wave never reads it."""

    __tablename__ = "wave_items"
    __table_args__ = (UniqueConstraint("session_id", "ref", name="uq_wave_items_session_ref"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    session_id: Mapped[str] = mapped_column(ForeignKey("wave_sessions.id", ondelete="CASCADE"))
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    first_handed_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    last_handed_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    handed_count: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    position: Mapped[int] = mapped_column(Integer)  # the order of first hand-outs in the session, from 0
    ref: Mapped[str] = mapped_column(String(64))
    nd_song_id: Mapped[str | None] = mapped_column(String(64))
    key: Mapped[str] = mapped_column(String(64))  # the vector key (nd:<song> or the ref)
    artist: Mapped[str] = mapped_column(String(256), default="", server_default="")
    title: Mapped[str] = mapped_column(String(256), default="", server_default="")
    generator: Mapped[str] = mapped_column(String(32))  # `wave.top_generator`
    gens: Mapped[dict[str, Any] | None] = mapped_column(JSONB)  # generator -> best position in its list
    familiar: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    score: Mapped[float] = mapped_column(Float, default=0, server_default="0")
    sim: Mapped[float | None] = mapped_column(Float)
    value: Mapped[float | None] = mapped_column(Float)  # `wave.value` the pick ranked it by (none: the seed)


class SmartSession(Base):
    """One run of the smart shuffle of a playlist or of «Любимое»: the order of the own songs
    and the recommendations the Hub put between them. `state_json` — what the session needs to go on after a
    restart (`app.mixes.smart`); the rest is for the analytics."""

    __tablename__ = "smart_sessions"
    __table_args__ = (Index("ix_smart_sessions_user_context", "user_id", "context", "created_at"),)

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    context: Mapped[str] = mapped_column(String(80))  # "liked" or "playlist:<Navidrome id>"
    title: Mapped[str | None] = mapped_column(String(256))  # the playlist's name as the client sent it
    own_count: Mapped[int] = mapped_column(Integer, default=0)
    per_rec: Mapped[int] = mapped_column(Integer, default=3)  # own songs per recommendation
    first_id: Mapped[str | None] = mapped_column(String(80))  # the song it started from (tapped or playing)
    taste_model: Mapped[str | None] = mapped_column(String(8))
    origin: Mapped[str | None] = mapped_column(String(32))
    client: Mapped[str | None] = mapped_column(String(32))
    next_calls: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    state_json: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)


class SmartItem(Base):
    """A recommendation a smart shuffle handed out, once per session (analytics; `state` follows the user)."""

    __tablename__ = "smart_items"
    __table_args__ = (UniqueConstraint("session_id", "ref", name="uq_smart_items_session_ref"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    session_id: Mapped[str] = mapped_column(ForeignKey("smart_sessions.id", ondelete="CASCADE"))
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    handed_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    position: Mapped[int] = mapped_column(Integer)  # the order of hand-outs in the session, from 0
    slot: Mapped[int] = mapped_column(Integer)  # which recommendation place of the list it took
    ref: Mapped[str] = mapped_column(String(64))
    nd_song_id: Mapped[str | None] = mapped_column(String(64))
    fingerprint: Mapped[str] = mapped_column(String(1024), default="", server_default="")
    artist: Mapped[str] = mapped_column(String(256), default="", server_default="")
    title: Mapped[str] = mapped_column(String(256), default="", server_default="")
    generator: Mapped[str] = mapped_column(String(32))
    gens: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    familiar: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    score: Mapped[float] = mapped_column(Float, default=0, server_default="0")
    sim: Mapped[float | None] = mapped_column(Float)  # closeness by sound to the playlist's center
    value: Mapped[float | None] = mapped_column(Float)
    state: Mapped[str] = mapped_column(String(12), default="handed", server_default="handed")  # handed/added/hidden


class SmartHidden(Base):
    """«Не рекомендовать в этом плейлисте»: a track the user hid from the recommendations of one context. Not the
    global «Не нравится» (`Dislike`): the track stays everywhere else."""

    __tablename__ = "smart_hidden"
    __table_args__ = (UniqueConstraint("user_id", "context", "fingerprint", name="uq_smart_hidden"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    context: Mapped[str] = mapped_column(String(80))
    fingerprint: Mapped[str] = mapped_column(String(1024))
    ref: Mapped[str | None] = mapped_column(String(64))
    nd_song_id: Mapped[str | None] = mapped_column(String(64))
    artist: Mapped[str] = mapped_column(String(256), default="", server_default="")
    title: Mapped[str] = mapped_column(String(256), default="", server_default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class ForYouSeen(Base):
    """The issue of a list of «Для вас» the user opened last (app/api/for_you.py): a newer one is «новый»."""

    __tablename__ = "for_you_seen"

    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    kind: Mapped[str] = mapped_column(String(16), primary_key=True)  # mix / weekly
    issue: Mapped[str] = mapped_column(String(32))


class DiscoveryIssue(Base):
    """One week's «Открытия недели» (app/mixes/discover.py): catalog tracks of artists the user has not heard.
    Issues are kept — an old week can be opened again; a track that was in one is not picked for another."""

    __tablename__ = "discovery_issues"
    __table_args__ = (UniqueConstraint("user_id", "week", name="uq_discovery_issues"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    week: Mapped[date] = mapped_column(Date)  # the Monday it is of, in the users' local time
    tracks_json: Mapped[list[Any]] = mapped_column(JSONB, default=list)  # CatalogTrack dumps, in order
    stats_json: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
