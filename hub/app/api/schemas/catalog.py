"""The catalog as the library owns it: search, a track's files and their history, namesakes."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import Field

from app.api.schemas.library import LibTrackOut
from app.catalog.models import CatalogArtist, CatalogPlaylist
from app.catalog.schemas import AlbumOut, DownloadStepOut, FileOut, TrackOut
from app.models.library import FileEventKind
from app.providers.base import Candidate
from app.schema import Schema


class TrackFileOut(FileOut):
    """A file of a track in the library (`library.files`): the main one plays, the others are kept beside it."""

    id: int
    main: bool = False
    name: str  # the file's name in the library
    acquired_at: datetime
    source_url: str | None = None
    download_id: int | None = None  # the download that brought it, when it kept its journal (`steps`)


class FileEventOut(Schema):
    """A line of the journal of a track's files: `kind` added / main / trashed / restored / lost; `why` download /
    upload / picked / upgrade / listener / revert / missing."""

    id: int
    kind: FileEventKind
    why: str
    at: datetime
    who: str | None = None
    file: FileOut
    name: str | None = None
    file_id: int | None = None  # the file, while the track has it
    can_restore: bool = False  # «trashed»: the trash folder keeps it still


class TrackFilesOut(Schema):
    """A track's files (`/file/<track>`): the files it has, the main one first, and their journal, the latest
    first."""

    track_id: int
    artist: str
    title: str
    files: list[TrackFileOut] = []
    events: list[FileEventOut] = []
    trash_days: int


class DownloadStepsOut(Schema):
    """How a file came: the journal of the download that brought it."""

    steps: list[DownloadStepOut] = []
    download_id: int | None = None  # the download itself, when it is the asker's own (its page has more: the files found)


class NamesakeIn(Schema):
    """Releases of an artist of the catalog that are a namesake's («это другой TAK»), or — to bring back — the
    ones that are theirs after all (`album_refs` None: everything excluded of the artist)."""

    artist_ref: str = Field(min_length=3, max_length=64)
    album_refs: list[str] | None = Field(default=None, max_length=500)


class NamesakeOut(Schema):
    artist_ref: str
    artist: str
    album_ref: str
    title: str
    record_type: str | None = None
    year: int | None = None
    cover_url: str | None = None


class SearchArtistOut(CatalogArtist):
    found_in: list[str] = []
    # kept out of the artists shown (after them, for «Показать скрытые»): hidden — by hand; empty — a page with no music
    hidden: Literal["hidden", "empty"] | None = None


class SearchTrackOut(TrackOut):
    found_in: list[str] = []


class SearchOut(Schema):
    library: list[LibTrackOut] = []
    artists: list[SearchArtistOut] = []
    albums: list[AlbumOut] = []
    tracks: list[SearchTrackOut] = []
    playlists: list[CatalogPlaylist] = []
    tracks_next: int | None = None  # offset of the next page of tracks (GET /api/search/tracks); None — that's all
    errors: list[str] = []  # e.g. "Deezer недоступен"


class CatalogPlaylistOut(Schema):
    playlist: CatalogPlaylist
    tracks: list[TrackOut] = []
    local_tracks: int = 0
    skipped: int = 0


class SearchMineOut(Schema):
    """What a listener keeps, searched: the artists they follow and the tracks of their playlists and «Любимое»."""

    artists: list[CatalogArtist] = []
    tracks: list[TrackOut] = []


class CoverOptionOut(Schema):
    key: str
    title: str
    artist: str
    source: str
    track_id: int | None = None


class CoverSearchOut(Schema):
    covers: list[CoverOptionOut]
    incomplete: bool = False


class SearchTracksOut(Schema):
    """A further page of the catalog track search."""

    tracks: list[SearchTrackOut] = []
    next_offset: int | None = None  # None — the end of the results


class ProviderSearchOut(Schema):
    candidates: list[Candidate] = []
    errors: list[str] = []
