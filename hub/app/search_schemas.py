"""Search result shapes shared by `app.search` and the `/api/search` router."""

from __future__ import annotations

from typing import Literal

from app.catalog.models import CatalogArtist, CatalogPlaylist
from app.catalog.schemas import AlbumOut, TrackOut
from app.library.schemas import LibTrackOut
from app.providers.base import Candidate
from app.schema import Schema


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
