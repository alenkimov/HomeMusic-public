"""Downloads and listening before a file is kept: what is asked for, how it goes."""

from __future__ import annotations

from typing import Literal

from pydantic import Field

from app.imports.schemas import ImportSource
from app.providers.base import Candidate
from app.schema import Schema


class DownloadTrackIn(Schema):
    """A track to download. Either catalog data (artist/title + refs) or a concrete provider candidate."""

    artist: str
    title: str
    album: str | None = None
    duration_s: int | None = None
    isrc: str | None = None
    explicit: bool | None = None
    version: str | None = None
    catalog_ref: str | None = None  # "dz:123" track ref (gives album/tags)
    candidate: Candidate | None = None  # user picked this exact file (provider search)


class DownloadIn(Schema):
    items: list[DownloadTrackIn] = []
    track_refs: list[str] = []
    album_ref: str | None = None
    artist_ref: str | None = None  # whole discography
    record_types: list[str] = ["album", "single", "ep"]  # for artist_ref
    playlist_id: str | None = None
    playlist_ids: list[str] = Field(default_factory=list, max_length=50)  # several playlists at once
    new_playlist_name: str | None = None
    force: bool = False  # re-download even if owned (new file next to the old one)


class ListenOut(Schema):
    """What plays for a catalog track before it is downloaded (GET /api/listen)."""

    ref: str
    kind: Literal["full", "library"]  # the file a download would pick / own file
    artist: str
    title: str
    duration_s: int | None = None
    provider: str | None = None  # hitmoz / hitmos_fm / ytdlp for "full"
    bitrate_kbps: int | None = None
    # the file that plays, as the player says it: where it came from (a provider; "upload"), what it is (mp3, flac,
    # opus…), and what it sounds like when that is less than it says (`library.probe.sounds_like`)
    source: str | None = None
    codec: str | None = None
    sounds_like_kbps: int | None = None
    file_uid: str | None = None  # an own file: which one (`FileOut.uid`)
    audio_ref: str | None = None
    page_url: str | None = None
    nd_song_id: str | None = None  # "library": the Navidrome song (♥, the app's player)
    track_id: int | None = None  # the Hub's track, if the Hub knows the song (tags, playlists)
    stream_url: str  # audio with Range support, same session cookie


class ListenPrefetchIn(Schema):
    """Catalog tracks on the user's screen, top first (POST /api/listen/prefetch); replaces the previous list."""

    refs: list[str] = Field(default_factory=list, max_length=100)


class ListenPrefetchOut(Schema):
    queued: int  # tracks whose file is not picked yet and will be, in this order


class DownloadBatchOut(Schema):
    batch_id: int
    queued: int
    already_owned: int
    playlist_id: str | None = None
    expanding: bool = False  # catalog refs are turned into items by a background job; `queued` doesn't count them


class DownloadGroupOut(Schema):
    """A group of «Загрузки»: a transfer's downloads, a mix's, the wave's, the better files' — or the user's own."""
    key: str  # own / import:<id> / mix / wave / upgrade
    origin: str | None = None
    import_id: int | None = None
    source: ImportSource | None = None  # the transfer's service
    title: str | None = None  # the transfer's collection or account
    import_status: str | None = None
    now: int = 0  # under way
    review: int = 0  # need the user: failed / a file to choose
    done: int = 0  # done or cancelled


class DownloadsOverviewOut(Schema):
    now: int = 0
    review: int = 0
    done: int = 0
    groups: list[DownloadGroupOut] = []


class DownloadGroupIn(Schema):
    group: str = Field(min_length=1, max_length=40)


class DownloadIdsIn(Schema):
    ids: list[int] = Field(min_length=1, max_length=5000)


class RetryIn(Schema):
    candidate_index: int | None = None
    candidate_ref: str | None = Field(default=None, max_length=300)
    url: str | None = None  # hitmoz/hitmos.fm song page or a YouTube link


class DownloadLinkIn(Schema):
    url: str = Field(min_length=1)
