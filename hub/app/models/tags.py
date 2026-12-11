"""Tags: a track's languages, genres and the user's own."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from sqlalchemy import (
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    column,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, utcnow

TagMark = Literal["yes", "no"]  # a tag in a filter: the tracks must have it / must not


TagGroup = Literal["lang", "genre", "context", "mood", "own"]  # auto Hub groups or the user's own


class Tag(Base):
    """A tag tracks are filtered by (app/tags.py). `group`: lang / genre — everyone's, set by the Hub itself; own —
    a user's (`user_id`), set by hand."""

    __tablename__ = "tags"
    __table_args__ = (
        Index("ix_tags_group_user", "group", "user_id"),
        Index(
            "uq_tags_user_emoji",
            "user_id",
            func.replace(func.replace(column("emoji"), func.chr(65039), ""), func.chr(65038), ""),
            unique=True,
            postgresql_where=column("user_id").is_not(None) & column("emoji").is_not(None),
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    group: Mapped[TagGroup] = mapped_column(String(8))
    name: Mapped[str] = mapped_column(String(64))
    code: Mapped[str | None] = mapped_column(String(16))  # of a language (ja, en...), «instrumental»
    emoji: Mapped[str | None] = mapped_column(String(16))  # optional icon: user-chosen (own) or flag (lang)
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class TrackTag(Base):
    """A tag on a track. `auto`: the Hub set it (and takes it off when it no longer holds)."""

    __tablename__ = "track_tags"

    track_id: Mapped[int] = mapped_column(ForeignKey("tracks.id", ondelete="CASCADE"), primary_key=True)
    tag_id: Mapped[int] = mapped_column(ForeignKey("tags.id", ondelete="CASCADE"), primary_key=True, index=True)
    auto: Mapped[bool] = mapped_column(Boolean, default=False)


class TagRemoved(Base):
    """A tag the Hub would set by itself, taken off this track by hand: it is not set again."""

    __tablename__ = "tags_removed"

    track_id: Mapped[int] = mapped_column(ForeignKey("tracks.id", ondelete="CASCADE"), primary_key=True)
    tag_id: Mapped[int] = mapped_column(ForeignKey("tags.id", ondelete="CASCADE"), primary_key=True, index=True)


class TagSelection(Base):
    """«Подборка по тегам»: a saved filter — where to look (`scope`: liked / playlist:<id> / library) and which tags
    are wanted or left out. It holds no tracks: the list is made anew every time it is opened."""

    __tablename__ = "tag_selections"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(128))
    scope: Mapped[str] = mapped_column(String(80))
    filter_json: Mapped[dict[str, TagMark]] = mapped_column(JSONB, default=dict)  # tag id / "untagged" -> its mark
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class TagAlias(Base):
    """Learned mapping of a raw service/file tag token to canonical `(group, name)` targets.

    Unknown tokens accumulate with `status="pending"` and are never shown raw in the UI; the nightly AI pass
    classifies them once into `status="mapped"` (with canonical targets) or `status="ignored"`.
    """

    __tablename__ = "tag_aliases"

    raw_key: Mapped[str] = mapped_column(String(128), primary_key=True)
    sample: Mapped[str] = mapped_column(String(128))
    targets_json: Mapped[list[dict[str, str]]] = mapped_column(JSONB, default=list)
    status: Mapped[str] = mapped_column(String(16), index=True, default="pending")
    by: Mapped[str] = mapped_column(String(16), default="pending")
    seen_count: Mapped[int] = mapped_column(Integer, default=1)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
