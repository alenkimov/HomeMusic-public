"""Artists: their names, their catalog profiles, who is credited on a track or an album, their looks."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import (
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    String,
    Text,
    column,
    event,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.matching.search_keys import fold_text
from app.models.base import Base, utcnow


class ArtistBanner(Base):
    """The wide picture over an artist's page (app/catalog/banners.py): kept on the Hub. No `image`: there is none —
    looked for again some time after `checked_at`."""

    __tablename__ = "artist_banners"

    artist_ref: Mapped[str] = mapped_column(String(64), primary_key=True)
    image: Mapped[bytes | None] = mapped_column(LargeBinary)  # a JPEG
    key: Mapped[str | None] = mapped_column(String(16))  # changes with the picture, for the caches of a page
    checked_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class Artist(Base):
    """An artist as the Hub knows them (app/library/artists.py): the one name the library is written in."""

    __tablename__ = "artists"
    __table_args__ = (
        Index("ix_artists_folded", "folded"),
        Index("ix_artists_folded_trgm", "folded", postgresql_using="gin", postgresql_ops={"folded": "gin_trgm_ops"}),
        Index("ix_artists_editions_dirty", "id", postgresql_where=column("editions_dirty").is_(True)),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(300))
    folded: Mapped[str] = mapped_column(Text, default="", server_default="")
    discography_refresh_after: Mapped[datetime | None] = mapped_column(DateTime)
    editions_dirty: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true")
    editions_checked_at: Mapped[datetime | None] = mapped_column(DateTime)
    genre_sources: Mapped[dict[str, list[str]] | None] = mapped_column(JSONB)
    genres_checked_at: Mapped[datetime | None] = mapped_column(DateTime)
    merged_into_id: Mapped[int | None] = mapped_column(ForeignKey("artists.id", deferrable=True), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class ArtistName(Base):
    """A spelling an artist is known by: whose a bare name is, where nothing but the name says who made the music.
    `key`: the spelling without the letters' case, one artist's only. `source`: where it came from (catalog /
    library / manual)."""

    __tablename__ = "artist_names"
    __table_args__ = (
        Index("ix_artist_names_folded", "folded"),
        Index("ix_artist_names_folded_trgm", "folded", postgresql_using="gin", postgresql_ops={"folded": "gin_trgm_ops"}),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    artist_id: Mapped[int] = mapped_column(ForeignKey("artists.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(300))
    key: Mapped[str] = mapped_column(String(300), unique=True)
    folded: Mapped[str] = mapped_column(Text, default="", server_default="")
    source: Mapped[str] = mapped_column(String(16), default="library")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


@event.listens_for(Artist, "before_insert")
@event.listens_for(Artist, "before_update")
def _sync_artist_folded(_mapper: object, _connection: object, target: Artist) -> None:
    target.folded = fold_text(target.name)


@event.listens_for(ArtistName, "before_insert")
@event.listens_for(ArtistName, "before_update")
def _sync_artist_name_folded(_mapper: object, _connection: object, target: ArtistName) -> None:
    target.folded = fold_text(target.name)


class ArtistProfileCheck(Base):
    """How many releases of its own a catalog's record of an artist has, as last looked (`app/catalog/profiles.py`):
    none — an empty page («BONES» on Spotify with no music) that the search does not show among the artists."""

    __tablename__ = "artist_profile_checks"

    ref: Mapped[str] = mapped_column(String(64), primary_key=True)
    releases: Mapped[int] = mapped_column(Integer)
    checked_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    # how many lookings in a row found it empty: an empty one is looked at again ever later (`profiles.AGAIN_DAYS`)
    empty_streak: Mapped[int] = mapped_column(Integer, default=0, server_default="0")


class HiddenArtistProfile(Base):
    """A catalog's record of an artist hidden from the search by hand, for the whole server (a namesake with some
    music nobody here wants to see): shown by «Показать скрытые», brought back in «Скрытое»."""

    __tablename__ = "hidden_artist_profiles"

    ref: Mapped[str] = mapped_column(String(64), primary_key=True)
    name: Mapped[str] = mapped_column(String(512))
    picture_url: Mapped[str | None] = mapped_column(String(1024))
    hidden_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    hidden_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class ArtistRef(Base):
    """A catalog's own record of an artist ("dz:8874422"), and who that is here. An artist may have several."""

    __tablename__ = "artist_refs"

    ref: Mapped[str] = mapped_column(String(64), primary_key=True)
    artist_id: Mapped[int] = mapped_column(ForeignKey("artists.id", ondelete="CASCADE"), index=True)
    page_json: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    tied_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class TrackArtist(Base):
    """Who a track is by, in the order of its credits: the line in `Track.artist` is these artists' names."""

    __tablename__ = "track_artists"

    track_id: Mapped[int] = mapped_column(ForeignKey("tracks.id", ondelete="CASCADE"), primary_key=True)
    position: Mapped[int] = mapped_column(Integer, primary_key=True)
    artist_id: Mapped[int] = mapped_column(ForeignKey("artists.id", ondelete="CASCADE"), index=True)


class AlbumArtist(Base):
    """Whose an album is, as `TrackArtist` says of a track."""

    __tablename__ = "album_artists"

    album_id: Mapped[int] = mapped_column(ForeignKey("albums.id", ondelete="CASCADE"), primary_key=True)
    position: Mapped[int] = mapped_column(Integer, primary_key=True)
    artist_id: Mapped[int] = mapped_column(ForeignKey("artists.id", ondelete="CASCADE"), index=True)


class ArtistLook(Base):
    """How an artist is shown, as the listeners chose (app/library/looks.py): the round photo and the wide picture
    over their page. `*_choice` None: as by itself. The pictures chosen are kept here (JPEG)."""

    __tablename__ = "artist_looks"

    artist_id: Mapped[int] = mapped_column(ForeignKey("artists.id", ondelete="CASCADE"), primary_key=True)
    photo_choice: Mapped[str | None] = mapped_column(String(80))  # profile:<ref> / album / own
    photo_image: Mapped[bytes | None] = mapped_column(LargeBinary, deferred=True)  # a picture of one's own (kept though another is chosen)
    photo_key: Mapped[str | None] = mapped_column(String(16))
    banner_choice: Mapped[str | None] = mapped_column(String(320))  # name:<spelling> / none / own
    banner_image: Mapped[bytes | None] = mapped_column(LargeBinary, deferred=True)
    banner_key: Mapped[str | None] = mapped_column(String(16))
    by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class ArtistLink(Base):
    """Two artists that are projects of one person: each is named on the other's page. `low_id` < `high_id`."""

    __tablename__ = "artist_links"

    low_id: Mapped[int] = mapped_column(ForeignKey("artists.id", ondelete="CASCADE"), primary_key=True)
    high_id: Mapped[int] = mapped_column(ForeignKey("artists.id", ondelete="CASCADE"), primary_key=True, index=True)


class ArtistApart(Base):
    """Two artists a listener said are not one («это другой»): not offered to be joined again."""

    __tablename__ = "artist_apart"

    low_id: Mapped[int] = mapped_column(ForeignKey("artists.id", ondelete="CASCADE"), primary_key=True)
    high_id: Mapped[int] = mapped_column(ForeignKey("artists.id", ondelete="CASCADE"), primary_key=True, index=True)
