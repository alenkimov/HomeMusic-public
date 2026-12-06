"""A download as the apps see it: what was asked, how far it got, what it found."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import Field

from app.catalog.schemas import DownloadStepOut
from app.imports.schemas import ImportSource
from app.providers.base import Candidate
from app.schema import Schema


class DownloadItemOut(Schema):
    id: int
    batch_id: int
    status: str
    progress: float
    artist: str
    title: str
    album: str | None = None
    duration_s: int | None = None
    provider: str | None = None
    error: str | None = None
    # what the error is, for the page to tell by: not_found / no_catalog_record / rejected / none_fit; none — other
    error_kind: Literal["not_found", "no_catalog_record", "rejected", "none_fit"] | None = None
    warnings: list[str] = []
    track_id: int | None = None
    attach_to_track_id: int | None = None  # a manually selected file goes into this existing recording
    nd_song_id: str | None = None  # Navidrome song once imported and scanned
    playlist_id: str | None = None  # target Navidrome playlist of the batch
    track_ref: str | None = None  # catalog track the item was made from (dz:…)
    # queued by an import, a mix or the wave, nobody asked to download it: not shown as a download; false once the
    # track is downloaded explicitly too
    quiet: bool = False
    import_id: int | None = None  # queued by this import (`/api/imports`)
    origin: str | None = None  # who queued a quiet one: import / mix / wave / upgrade (`owned.origin`)
    candidates: list[Candidate] | None = None  # only in detail view
    # the journal, only in detail view: the steps in order — {t, kind: info/ok/warn/bad, text, failed_provider?, cand?: the file
    # the step is about ({artist, title, provider, bitrate_kbps, duration_s, page_url})}
    log: list[DownloadStepOut] | None = None
    chosen: Candidate | None = None
    hidden: bool = False  # taken off the list by the user (comes with an event: other open pages drop it too)
    created_at: datetime
    updated_at: datetime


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
