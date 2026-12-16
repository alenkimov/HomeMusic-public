"""Catalog-linked version deduplication: identical recordings across platforms collapse cleanly."""

from __future__ import annotations

from app.library.versions import _dedupe_catalog_order, _Group
from app.models.library import Track, TrackFile


def _track(tid: int, *, duration_s: int | None = 148, isrc: str | None = None) -> Track:
    return Track(id=tid, artist="Queen", title="We Will Rock You", duration_s=duration_s, isrc=isrc)


def test_dedupe_catalog_order_collapses_same_recording_and_keeps_distinct_ones():
    tracks: dict[int, Track] = {
        8467: _track(8467, duration_s=122, isrc="GBUM71029618"),
        25067: _track(25067, duration_s=104, isrc="GBUM72403911"),
        25083: _track(25083, duration_s=148, isrc=None),
        25085: _track(25085, duration_s=148, isrc="GBUM71703576"),
        25087: _track(25087, duration_s=148, isrc="GBUM71703576"),
        25090: _track(25090, duration_s=210, isrc="GBUM71709999"),  # different duration + conflicting ISRC
    }
    group = _Group(
        members=set(tracks),
        originals={8467},
        labels={
            25067: "megan thee stallion version",
            25083: "raw sessions version",
            25085: "raw sessions version",
            25087: "raw sessions version",
            25090: "raw sessions version",
        },
    )
    order = [8467, 25067, 25083, 25085, 25087, 25090]

    # Without files: prefers the copy with ISRC (25085 over 25083), keeps distinct 25090.
    result = _dedupe_catalog_order(order, tracks, group, files={}, keep_id=8467)
    assert result == [8467, 25067, 25085, 25090]

    # With a file on 25087: prefers the filed copy.
    file_row = TrackFile(id=1, track_id=25087, path="Queen/raw.mp3", uid="u1")
    filed = _dedupe_catalog_order(order, tracks, group, files={25087: file_row}, keep_id=8467)
    assert filed == [8467, 25067, 25087, 25090]

    # When viewing 25083 itself: never hides keep_id.
    self_view = _dedupe_catalog_order(order, tracks, group, files={25087: file_row}, keep_id=25083)
    assert self_view == [8467, 25067, 25083, 25090]
