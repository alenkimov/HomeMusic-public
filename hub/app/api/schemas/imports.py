"""Transfers from music services: starting one, what it found, picking what to take."""

from __future__ import annotations

from typing import Literal

from pydantic import Field

from app.imports.schemas import ImportItemOut, ImportMode, ImportSource
from app.schema import Schema

ImportMethod = Literal["device", "token", "profile", "password", "link", "saved"]


class ImportIn(Schema):
    source: ImportSource = "yandex"
    method: ImportMethod = "device"
    token: str | None = None  # method "token"
    connection_id: int | None = None  # method "saved": a session belonging to this user
    url: str | None = None  # method "profile": a link to the profile or the login; "link": to a playlist or an album
    # method "password" (VK): used for the sign-in only, never kept beyond it
    login: str | None = None
    password: str | None = None


class ImportAuthIn(Schema):
    """What VK asked for at the sign-in: the code, or what its captcha page answered with (`success_token`)."""

    code: str | None = None
    captcha: str | None = None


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


class ImportStartIn(Schema):
    collection_ids: list[int]  # what to move; the rest is left out
    mode: ImportMode = "economy"
    download_albums: bool = False  # liked albums: download them whole (else only ★ the owned ones)
    keep_token: bool = False  # keep the sign-in for «Обновить»
    copy_likes: bool = True  # false: bring the source's liked tracks as an ordinary playlist
    # «После переноса»: every track of the chosen likes and playlists, once the library has it, also gets…
    star: bool = False  # … a ♥
    playlist_ids: list[str] = Field(default_factory=list, max_length=50)  # … a place in these playlists
    tag_ids: list[int] = Field(default_factory=list, max_length=50)  # … these tags


class ImportItemsOut(Schema):
    items: list[ImportItemOut]
    total: int


class ImportPickOut(Schema):
    download_item_id: int
