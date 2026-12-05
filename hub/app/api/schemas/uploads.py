"""Files the user uploads: their tags, their match in the catalog, filing them."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import Field

from app.schema import Schema


class UploadMatch(Schema):
    """The song of the catalog an uploaded file was told to be (`library/recognize.py`)."""

    state: Literal["found", "doubt", "none"]
    why: str | None = None  # of a doubt: what speaks against the record
    by_hand: bool = False  # the listener picked the record
    ref: str | None = None
    title: str | None = None
    artist: str | None = None
    artists: list[str] = []
    album: str | None = None
    album_artist: str | None = None
    album_artists: list[str] = []  # everyone the release is credited to (the main one first)
    album_ref: str | None = None  # the release in the catalog: its page shows what it is
    record_type: str | None = None  # album / single / ep / compile
    year: int | None = None
    duration_s: int | None = None
    cover_url: str | None = None
    track_no: int | None = None


class UploadTwin(Schema):
    """The library's track an uploaded file is of already."""

    track_id: int
    title: str
    artist: str
    album: str | None = None
    codec: str | None = None
    bitrate_kbps: int | None = None
    by: Literal["sound", "name"]  # how it was told: the same recording by its sound, or the same names and length
    # by the sound: it is the same recording — or only alike (false): a version in another language, a cover over
    # the same music; then the file is another track, and the form only says what it is like
    sure: bool = True
    better: bool = False  # the uploaded file is better than the library's (lossless, or a higher bitrate)


class CoverInfoOut(Schema):
    """A picture inside a file (`library.artwork.cover_info`): the mark of its bytes — one picture in two files is told
    by it —, its size in pixels, its kind and its weight."""

    hash: str
    size: int
    w: int | None = None
    h: int | None = None
    format: str | None = None


class UploadTagsOut(Schema):
    """What an uploaded file's tags say (`library.tagger`), as the upload page reads them."""

    title: str | None = None
    artist: str | None = None
    artists: list[str] = []
    album: str | None = None
    album_artist: str | None = None
    track_no: int | None = None
    disc_no: int | None = None
    year: int | None = None
    genre: str | None = None
    duration_s: float | None = None
    has_cover: bool = False
    cover_info: CoverInfoOut | None = None


class UploadOut(Schema):
    id: int
    orig_name: str
    size: int
    status: str
    tags: UploadTagsOut = UploadTagsOut()
    error: str | None = None
    created_at: datetime
    artists: list[str] = []  # the artists read out of the file's line of them, the main one first
    codec: str | None = None
    bitrate_kbps: int | None = None
    twin: UploadTwin | None = None
    match: UploadMatch | None = None  # what song of the catalog the file is
    weak: bool = False  # the file is heard to be poor (`library/quality.py`)
    # the file's own names, read out of its tags and — where they are empty — its name
    title: str = ""
    artist: str = ""
    single: bool = False  # its «album» is no album: nothing, «Single», the track's own name
    duration_s: float | None = None  # the library has this recording


class UploadTrackIn(Schema):
    """A file to bring into the library. `catalog`: as the song of the catalog it was told to be
    (`UploadOut.match`) — its name, artists and number are the catalog's then, and `title`/`artist` are not read.
    `album_key`: the album of the request it goes into (`UploadCommitIn.albums`) — the album's name, artist, year
    and cover are said there, once for all its files. Without a chosen album or a confirmed catalog release,
    the track is saved on its own."""

    upload_id: int
    catalog: bool = False
    title: str = ""
    artist: str = ""
    album_key: str | None = Field(default=None, max_length=600)
    year: int | None = None
    track_no: int | None = None  # its place in the album (none: the catalog's, else the file's own)
    # the file is another recording of the song the catalog took it for (`UploadOut.match`): it is filed under its own
    # names (`catalog` false) and tied to that record as a version (app/library/versions.py)
    version_of_match: bool = False
    # a record of the catalog that is only like the file is not to be weighed against it by the sound afterwards
    no_check: bool = False
    # another name the song is known by — the one its file had, where the listener keeps it (app/library/artists.py)
    also_title: str | None = Field(default=None, max_length=512)
    # track artwork: the catalog's or the one embedded in the file
    cover: Literal["catalog", "file"] | None = None
    # the library's track this file takes the place of the file of (the upload is the better one): it becomes
    # that track's file, not a track of its own
    replace_track_id: int | None = None


class UploadAlbumIn(Schema):
    """An album the files of a request go into, as the listener chose it among what its files and the catalog say.
    `release_of`: an upload whose catalog record stands on this release — the album is that release then (its kind,
    its catalog id). The cover: the catalog's picture of that upload's record (`cover_of_match`), or the picture
    inside an uploaded file (`cover_of_file`); neither — the album keeps the cover it has."""

    key: str = Field(max_length=600)
    title: str = Field(min_length=1, max_length=512)
    album_artist: str = Field(min_length=1, max_length=512)
    year: int | None = None
    single: bool = False  # a single: one file, the «album» is the track itself (its name is the track's)
    release_of: int | None = None
    cover_of_match: int | None = None
    cover_of_file: int | None = None


class UploadMatchIn(Schema):
    """Which record of the catalog a file is: `ref` — this one, picked by hand; none — look for it again."""

    ref: str | None = Field(default=None, max_length=64)


class UploadCommitIn(Schema):
    tracks: list[UploadTrackIn] = Field(max_length=200)
    albums: list[UploadAlbumIn] = Field(default_factory=list, max_length=200)
    playlist_ids: list[str] = Field(default_factory=list, max_length=50)  # several playlists at once
    star: bool = False  # the imported tracks go into «Любимое» too
    # the playlist that keeps what was uploaded together («Загружено 14 ноября»): the user's playlist of this name,
    # made when there is none — so the parts of one import, and the imports of one day, are one list
    keep_in: str | None = Field(default=None, max_length=200)
    tag_ids: list[int] = Field(default_factory=list, max_length=50)  # ... and get these tags


class UploadCommitOut(Schema):
    album_ids: list[int] = []  # the albums the files went into, in their order
    track_ids: list[int] = []  # the tracks they became
    weak: int = 0  # how many of them have a weak file: «Качество звука» looks for a better one
    # how many were filed under their own names with a record of the catalog only like them: «Качество звука»
    # settles by the sound whether the record is theirs
    unsure: int = 0
    imported: int
