"""An artist's most listened tracks, in the order of the catalogs that rank them: Spotify, Yandex, Apple Music, hitmoz."""

from __future__ import annotations

import logging

from app.catalog import namesakes
from app.catalog.models import ArtistPage, CatalogTrack
from app.matching.normalize import normalize_title
from app.mixes import sources

log = logging.getLogger(__name__)

WANT = 10  # popular tracks of an artist's page


def song(title: str) -> str:
    """A track's name as the list keeps one of each song by."""
    return normalize_title(title).text


def _same(a: str, b: str) -> bool:
    return normalize_title(a).text == normalize_title(b).text


def ranked(pages: list[ArtistPage]) -> list[tuple[CatalogTrack, str]]:
    """Fill the list in priority order and retain the service that gave each position."""
    result: list[tuple[CatalogTrack, str]] = []
    seen: set[str] = set()

    def add(tracks: list[CatalogTrack], service: str) -> None:
        for track in tracks:
            if len(result) >= WANT:
                return
            key = song(track.title) or track.ref
            if key not in seen:
                seen.add(key)
                result.append((track, service))

    def from_catalog(source: str, *, own_only: bool = False) -> list[CatalogTrack]:
        shelves = [[t for t in namesakes.own_tracks(p.artist.ref, p.top_tracks)
                    if not own_only or t.artist_ref == p.artist.ref or
                    (t.artist_ref is None and sources._key(t.artist) == sources._key(p.artist.name))]
                   for p in pages if p.artist.source == source]
        tracks = [t for shelf in shelves for t in shelf]
        if len(shelves) > 1:
            tracks.sort(key=lambda t: (t.spotify_plays if source == "sp" else t.rank) or 0, reverse=True)
            return tracks[:max(map(len, shelves))]
        return tracks

    add(from_catalog("sp"), "spotify")
    add(from_catalog("ym", own_only=bool(result)), "yandex")
    add(from_catalog("am"), "applemusic")
    if not result:
        add(from_catalog("dz"), "deezer")
    add(from_catalog("hm"), "hitmoz")
    return result
