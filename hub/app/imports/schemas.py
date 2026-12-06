"""A transfer of a collection from a music service as the apps see it (`app.imports`)."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import Field

from app.schema import Schema

ImportSource = Literal["yandex", "spotify", "vk"]  # a service music is transferred from


ImportMode = Literal["economy", "full"]


class ImportAuthOut(Schema):
    """Sign-in in progress. `device` (Yandex): the user enters `user_code` at `verification_url`. `code` (VK): the
    service sent the user a code, they type it here (`hint`: where it was sent; `wrong`: the last one did not fit).
    `captcha` (VK): the page at `verification_url` has to be passed, what it answers with is given here."""

    kind: Literal["device", "code", "captcha"] = "device"
    user_code: str = ""
    verification_url: str = ""
    hint: str | None = None
    wrong: bool = False
    expires_at: datetime


class ImportStatsOut(Schema):
    tracks: int = 0  # distinct tracks in the selected collections (likes, playlists)
    owned: int = 0  # of them in the library already
    to_download: int = 0  # the rest (an estimate before matching)
    est_bytes: int = 0  # disk space `to_download` takes (320 kbps)
    free_bytes: int | None = None  # free space on the music disk
    pending: int = 0  # rows not matched yet
    exact: int = 0
    probable: int = 0
    not_found: int = 0
    waiting: int = 0  # economy: matched, downloaded once listened to
    downloading: int = 0  # downloads of the import under way
    done: int = 0
    failed: int = 0


class ImportCollectionOut(Schema):
    id: int
    kind: Literal["likes", "playlist", "albums", "artists", "dislikes"]
    title: str
    selected: bool
    count: int
    owned: int = 0
    cover_url: str | None = None
    playlist_id: str | None = None  # the Hub's playlist made of the collection


class ImportDestinationOut(Schema):
    playlist_id: str | None = None  # None for «Любимое»
    name: str


class ImportFetchOut(Schema):
    """How the reading of the collection goes (`status` «fetching»): `queued` — waiting for a free hand, `running` —
    being read now (since `since`), `retrying` — an attempt failed (`last_error`), the next is at `next_at`."""

    state: Literal["queued", "running", "retrying"]
    attempt: int
    max_attempts: int
    since: datetime
    last_error: str | None = None
    next_at: datetime | None = None


class ImportOut(Schema):
    id: int
    source: ImportSource
    title: str | None = None
    # auth (waiting for the code) / fetching / preview (choose what to move) / running / done / failed / cancelled
    status: str
    mode: ImportMode
    account: str | None = None
    has_token: bool = False
    keep_token: bool = False
    can_sync: bool = False
    download_albums: bool = False
    auth: ImportAuthOut | None = None
    fetch: ImportFetchOut | None = None
    error: str | None = None
    stats: ImportStatsOut = Field(default_factory=ImportStatsOut)
    collections: list[ImportCollectionOut] = []
    destinations: list[ImportDestinationOut] = []
    created_at: datetime
    started_at: datetime | None = None
    finished_at: datetime | None = None


class ImportItemOut(Schema):
    id: int
    collection_id: int
    position: int
    kind: Literal["track", "album", "artist"]
    artist: str = ""
    title: str = ""
    album: str | None = None
    duration_s: int | None = None
    cover_url: str | None = None
    ref: str | None = None  # catalog track / album / artist
    match: str | None = None  # owned/exact/probable/not_found
    score: float | None = None
    # pending/waiting/queued/done/failed/not_found/skipped
    status: str
    nd_song_id: str | None = None  # in the library: plays from Navidrome
    track_id: int | None = None  # the Hub's track the item turned out to be
    download_item_id: int | None = None
    download_status: str | None = None
    error: str | None = None


class ImportDownloadActivityOut(Schema):
    id: int
    title: str
    artist: str
    cover_url: str | None = None
    status: Literal["searching", "downloading", "tagging", "importing"]
    progress: float
    provider: str | None = None
    searching: list[str]
    file_saved: bool


class ImportActivityOut(Schema):
    items: list[ImportDownloadActivityOut]
    more: int = 0


class ImportItemsOut(Schema):
    items: list[ImportItemOut]
    total: int
