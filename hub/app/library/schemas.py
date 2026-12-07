"""A library track as the player sees it (its card, `app.library.cards`), and one album in pieces as it is offered
for joining (`app.library.album_splits`)."""

from __future__ import annotations

from typing import Literal

from app.catalog.schemas import ArtistSourceOut, TrackOut
from app.schema import Schema


class LibTrackOut(Schema):
    id: int
    nd_song_id: str | None
    album_id: int | None
    artist: str
    title: str
    album: str | None
    album_artist: str | None
    track_no: int | None
    disc_no: int | None
    year: int | None
    duration_s: int | None
    bitrate_kbps: int | None
    codec: str | None
    explicit: bool | None
    source: str | None
    locked: bool
    warnings: list[str] = []
    path: str
    # a search found it by these — its other names, its artists' other spellings — not by what the row shows
    found_by: list[str] = []
    versions: int = 0  # how many recordings the song it is has here (0: it is nobody's version)


class NdSongOut(TrackOut):
    """A Navidrome song as a catalog-like track: `ref` "dz:…" when the Hub knows its Deezer record, else
    "nd:<song>". In /nd/liked, catalog-only favorites may be unowned without an ND id."""

    nd_album_id: str | None = None
    nd_artist_id: str | None = None
    nd_artist_ids: list[str | None] = []  # the library artists of `artists`, in their order (None: unknown)


class SplitCreditOut(Schema):
    name: str
    id: int | None  # the Hub's artist; none: nobody known by the name


class SplitSourceOut(Schema):
    """Where a part came from: a transfer of a service, or the source its files were downloaded from."""

    kind: Literal["import", "file"]
    service: str
    count: int  # its tracks that came so


class SplitPartOut(Schema):
    id: int
    title: str
    album_artist: str
    year: int | None
    track_count: int
    track_ids: list[int]  # in order: their cards are `POST /api/tracks/cards`
    has_cover: bool
    artists: list[SplitCreditOut]  # the part's credits, each with its page
    sources: list[SplitSourceOut]


class SplitAlbumsOut(Schema):
    title: str
    target_id: int  # the part the rest are joined into: the one with the most tracks
    key: str
    dismissed: bool  # someone said they are separate releases
    albums: list[SplitPartOut]


class ArtistPickOut(Schema):
    id: int
    name: str


class ArtistFindOut(ArtistPickOut):
    picture_url: str | None = None
    sources: list[ArtistSourceOut] = []
    library_tracks: int = 0
    discography_releases: int = 0
    discography_tracks: int | None = None
    discography_partial: bool = False
