"""Unit tests for artist discography track deduplication and per-list shuffle mode validation."""

from __future__ import annotations

from datetime import date
from typing import Literal

import pytest

from app import playback_modes
from app.catalog.artist_tracks import dedupe_discography_tracks
from app.catalog.schemas import AlbumOut, TrackOut


def _track(ref: str, title: str, *, artist: str = "Artist", isrc: str | None = None,
           owned: bool = False, unavailable: bool = False, library_track_id: int | None = None) -> TrackOut:
    return TrackOut(
        ref=ref, id=ref, source="sp", title=title, artist=artist,
        isrc=isrc, owned=owned, unavailable=unavailable, library_track_id=library_track_id,
    )


def _album(ref: str, title: str, record_type: Literal["album", "single", "ep", "compile"],
           tracks: list[TrackOut], *, year: int = 2022) -> AlbumOut:
    return AlbumOut(
        ref=ref, id=ref, source="sp", title=title, artist="Artist",
        record_type=record_type, year=year, release_date=date(year, 1, 1),
        tracks=tracks,
    )


def test_dedupe_skips_compilations_prefers_album_and_owned_and_keeps_distinct_versions():
    single = _album("sp:s1", "Hit Single", "single", [
        _track("sp:t_single", "Hit Song", isrc="USRC10000001"),
        _track("sp:t_live", "Hit Song (Live)"),
    ], year=2021)
    album = _album("sp:a1", "Main Album", "album", [
        _track("sp:t_album", "Hit Song", isrc="USRC10000001"),
        _track("sp:t_remaster", "Hit Song (Remastered 2022)"),
        _track("sp:t_deep", "Deep Cut"),
        _track("sp:t_dead", "Dead Track", unavailable=True),
    ], year=2022)
    greatest = _album("sp:c1", "Greatest Hits", "compile", [
        _track("sp:t_comp_only", "Compilation Only Track"),
    ], year=2024)
    owned_extra = _track("lib:77", "Deep Cut", owned=True, library_track_id=77)

    result = dedupe_discography_tracks([greatest, single, album], extra=[owned_extra])
    refs = [t.ref for t in result]

    # Compilation excluded, unavailable excluded, remaster & single copy collapsed into album cut,
    # live version preserved, owned library copy upgrades the unowned album duplicate.
    assert "sp:t_comp_only" not in refs
    assert "sp:t_dead" not in refs
    assert "sp:t_album" in refs and "sp:t_single" not in refs and "sp:t_remaster" not in refs
    assert "sp:t_live" in refs
    assert "lib:77" in refs and "sp:t_deep" not in refs
    assert len(result) == 3


def test_playback_mode_key_validation():
    assert playback_modes.clean_key("  playlist:12  ") == "playlist:12"
    for bad in ("", "   ", "has space", "x" * 129):
        with pytest.raises(ValueError):
            playback_modes.clean_key(bad)
