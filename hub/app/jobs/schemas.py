"""A download as the apps see it: what was asked, how far it got, what it found."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from app.catalog.schemas import DownloadStepOut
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
