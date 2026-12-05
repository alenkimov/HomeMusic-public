"""The library: its tracks, albums and artists, and their editing."""

from __future__ import annotations

from datetime import date, datetime
from typing import Annotated, Any, Literal

from pydantic import Field, StringConstraints

from app.catalog.schemas import ServiceLinkOut
from app.play_events import FavoriteTarget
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


class TrackSourceOut(Schema):
    """Where a library file came from: `source` is the provider (hitmoz/hitmos_fm/ytdlp) or upload/manual."""
    source: str | None
    source_url: str | None
    acquired_at: datetime


class LibAlbumOut(Schema):
    id: int
    uid: str
    title: str
    album_artist: str
    year: int | None
    release_type: str | None
    genre: str | None
    deezer_album_id: str | None
    track_count: int = 0
    has_cover: bool = False
    cover_url: str | None = None
    # the album itself (its name, its picture, merging) can be changed by who asks: all of its tracks are theirs
    can_edit: bool = True
    nd_album_id: str | None = None
    tracks: list[LibTrackOut] | None = None


class AlbumPatchIn(Schema):
    title: str | None = None
    album_artist: str | None = None
    year: int | None = None
    genre: str | None = None
    release_type: Literal["album", "single", "ep", "compilation"] | None = None


class AlbumCreateIn(Schema):
    title: str
    album_artist: str
    year: int | None = None
    genre: str | None = None
    release_type: Literal["album", "single", "ep", "compilation"] | None = "album"


class AlbumMergeIn(Schema):
    source_ids: list[int]
    target_id: int
    # what comes out («Объединение альбомов»): its name, its artist, the part whose picture it takes; none: the target's
    title: str | None = Field(default=None, max_length=512)
    album_artist: str | None = Field(default=None, max_length=512)
    cover_from: int | None = None


class AlbumEditionIn(Schema):
    source_ref: str = Field(min_length=1, max_length=128)


class AlbumEditionTrackOut(Schema):
    title: str
    duration_s: int | None = None
    disc_no: int | None = None
    track_no: int | None = None
    additional: bool = False


class AlbumEditionOut(Schema):
    release_id: int
    title: str
    artist: str
    year: int | None = None
    release_date: date | None = None
    record_type: str | None = None
    attached: bool = False
    cover_url: str | None = None
    track_count: int | None = None
    sources: list[str]
    links: list[ServiceLinkOut]
    tracks: list[AlbumEditionTrackOut]


class TracksDeleteIn(Schema):
    """The files of several tracks, deleted together. `dry`: nothing is deleted — only what would be is counted."""

    track_ids: list[int] = Field(min_length=1, max_length=20000)
    dry: bool = False


class TracksDeleteOut(Schema):
    deleted: int  # the tracks whose files went to the trash (`dry`: would go)
    kept: int  # left alone: somebody else keeps them, and the asker is no admin
    others: int  # of the deleted, the ones other listeners kept (an admin's deletion takes them out of their lists)
    mine: int  # of the deleted, the ones in the asker's own playlists or «Любимое»


class TracksMoveIn(Schema):
    track_ids: list[int]
    album_id: int


class TrackAlbumIn(Schema):
    album_id: int | None = Field(gt=0)
    release_id: int | None = Field(default=None, gt=0)


class TrackAlbumOut(Schema):
    album_id: int | None
    title: str | None
    can_change: bool


class TrackAlbumChoice(Schema):
    album_id: int | None = None
    release_id: int | None = None
    title: str
    artist: str
    year: int | None = None
    cover_url: str | None = None
    cover_match: bool = False
    in_tracklist: bool = False


class VersionOut(Schema):
    """A recording of a song (app/library/versions.py): a track of its own, and what it is among the others."""

    track_id: int
    title: str
    artist: str
    album: str | None = None
    duration_s: int | None = None
    label: str | None = None  # what it is, in a word: «старая версия», «Deluxe»
    preferred: bool = False
    catalog_link: bool = False
    cover_url: str | None = None
    ref: str | None = None
    verified_audio_ref: str | None = None
    nd_song_id: str | None = None
    codec: str | None = None
    bitrate_kbps: int | None = None
    has_file: bool = False


class VersionLabelOut(Schema):
    track_id: int
    ref: str | None = None
    nd_song_ids: list[str]
    source_urls: list[str]
    label: str


class VersionsOut(Schema):
    """The song a track is: every version of it, the preferred one first (one alone: the track is nobody's version)."""

    track_id: int
    song_id: int | None = None
    title: str
    versions: list[VersionOut] = []


class AlternateNameOut(Schema):
    id: int | None = None
    name: str
    source: str  # renamed / file / manual / catalog


class TrackEditOut(Schema):
    """What the window of a track's names shows (app/library/edits.py)."""

    track_id: int
    title: str
    artist: str
    # what the catalog calls it (None: the catalog does not know the song): what «вернуть» goes back to
    catalog_title: str | None = None
    catalog_artist: str | None = None
    renamed: bool = False
    # a song of a catalog: its artists are the catalog's (renamed as an artist, on their page); else they are
    # changed in «Исполнители»
    from_catalog: bool = False
    last_by: str | None = None
    last_at: datetime | None = None
    own_cover: bool = False
    cover_url: str | None = None
    album_id: int | None = None  # its album of the library, whose cover can be changed too
    album_title: str | None = None
    has_file: bool = False
    producer: str | None = None  # who made the beat, where the track's name said so
    # the other names it is known by (`id` None: the catalog's, which is not kept here and cannot be dropped)
    names: list[AlternateNameOut] = []


class AlbumEditOut(Schema):
    album_id: int | None = None
    title: str
    album_artist: str
    names: list[AlternateNameOut] = []
    can_edit: bool = True
    # a release of a catalog: its names are the catalog's — one of them is shown, more may be added; its artists are
    # the catalog's. Else every name is the person's to put right, and its artists are changed in «Исполнители»
    from_catalog: bool = False


class ArtistPickIn(Schema):
    """An artist picked in a form: one the Hub has (`id`), or a name (the artist of that spelling, or a new one)."""
    id: int | None = None
    name: str = Field("", max_length=300)


class ArtistShownOut(Schema):
    id: int
    name: str


class AlbumArtistsOut(Schema):
    album_id: int
    title: str
    artists: list[ArtistShownOut]
    tracks: int  # of its tracks, those by the album's artists: they follow when «И у треков альбома»


class AlbumArtistsIn(Schema):
    artists: list[ArtistPickIn] = Field(min_length=1, max_length=20)
    tracks: bool = True


class TrackArtistsOut(Schema):
    track_id: int
    title: str
    album_title: str | None = None
    artists: list[ArtistShownOut]
    feat: list[ArtistShownOut]  # the guests: after «feat.» in its line
    fixed: list[int] = []  # a song of a catalog: the catalog's artists — kept, first; others may be added


class TrackArtistsIn(Schema):
    artists: list[ArtistPickIn] = Field(min_length=1, max_length=20)
    feat: list[ArtistPickIn] = Field(default=[], max_length=20)


class AlbumNameIn(Schema):
    name: str = Field(min_length=1, max_length=512)


class AlbumRenameIn(Schema):
    title: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=512)]
    album_artist: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=512)] | None = None


class TrackPatchIn(Schema):
    title: str | None = None
    artist: str | None = None
    track_no: int | None = None
    disc_no: int | None = None
    genre: str | None = None
    explicit: bool | None = None


class StarIn(Schema):
    song_ids: list[str] = []
    album_ids: list[str] = []
    artist_ids: list[str] = []
    # catalog refs: owned tracks/albums are resolved to Navidrome ids
    catalog_album_ref: str | None = None
    # catalog tracks liked by an import and not downloaded yet (`StarredOut.refs`): only unstar applies
    refs: list[str] = []
    unstar: bool = False
    targets: list[FavoriteTarget] = Field(default_factory=list, max_length=500)
    event_id: str | None = Field(default=None, min_length=1, max_length=64)
    ts: datetime | None = None
    client: str = Field(default="pwa", min_length=1, max_length=32)
    context: str | None = Field(default=None, max_length=128)


class FavoriteSubjectOut(Schema):
    """A ♥ as the Hub keeps it: what it is of, every name it is known by, and whose it is — the listener's own, or one
    an import brought that the library holds."""

    target_type: Literal["track", "album", "artist"]
    key: str
    ref: str | None = None
    nd_id: str | None = None
    liked: bool
    liked_since: datetime | None = None
    event_id: str | None = None
    aliases: list[str]
    target_data: dict[str, Any] | None = None  # what the client said of it when it liked it, kept as it came
    provenance: Literal["own", "import"]


class StarredOut(Schema):
    """The current user's Navidrome stars (♥ in the Hub and the app's «Любимое»)."""

    song_ids: list[str] = []
    album_ids: list[str] = []
    artist_ids: list[str] = []
    subjects: list[FavoriteSubjectOut] = []
    # catalog tracks the user liked in another service (an import) that are not in the library yet
    refs: list[str] = []
