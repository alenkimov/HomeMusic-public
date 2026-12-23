"""Regression tests for F-029: missing or coverless local files must not poison album/track covers."""

from __future__ import annotations

from datetime import date

from app.catalog.models import CatalogAlbum, CatalogTrack
from app.db import session_scope
from app.library import albums, owned
from app.models.catalog import CatalogRelease, CatalogReleaseRef
from app.models.library import Album, Track
from tests.test_flow import env as env  # DB fixture
from tests.test_flow import src_mp3 as src_mp3  # required by env fixture


async def test_missing_local_cover_file_does_not_clobber_catalog_album_or_track_covers(env):
    async with session_scope() as s:
        album = Album(
            uid="deco27-animal",
            title="Animal",
            album_artist="DECO*27",
            year=2022,
            deezer_album_id="999001",
            cover_path="DECO27/Animal/nonexistent-cover.jpg",
        )
        s.add(album)
        await s.flush()
        s.add(Track(title="Track 1", artist="DECO*27", album_id=album.id, ref="dz:1001", fingerprint="fp-deco-1"))

    cat = CatalogAlbum(
        source="dz",
        id="999001",
        ref="dz:999001",
        title="Animal",
        artist="DECO*27",
        record_type="album",
        release_date=date(2022, 1, 1),
        nb_tracks=2,
        cover_url="https://cdn.example/animal.jpg",
        cover_small_url="https://cdn.example/animal-sm.jpg",
        tracks=[
            CatalogTrack(source="dz", id="1001", ref="dz:1001", title="Track 1", artist="DECO*27",
                         cover_url="https://cdn.example/t1.jpg", cover_small_url="https://cdn.example/t1-sm.jpg"),
            CatalogTrack(source="dz", id="1002", ref="dz:1002", title="Track 2", artist="DECO*27",
                         cover_url="https://cdn.example/t2.jpg", cover_small_url="https://cdn.example/t2-sm.jpg"),
        ],
    )
    async with session_scope() as s:
        [out] = await owned.annotate_albums(s, [cat])

    assert out.cover_url == "https://cdn.example/animal.jpg"
    assert out.tracks is not None
    assert out.tracks[0].cover_url == "https://cdn.example/t1.jpg"
    assert out.tracks[1].cover_url == "https://cdn.example/t2.jpg"


async def test_catalog_cover_url_reads_release_ref_snapshot(env):
    async with session_scope() as s:
        album = Album(uid="ref-cover-album", title="Ref Album", album_artist="Artist", year=2024)
        s.add(album)
        await s.flush()
        rel = CatalogRelease(album_id=album.id)
        s.add(rel)
        await s.flush()
        s.add(CatalogReleaseRef(
            ref="dz:777888",
            release_id=rel.id,
            album_json={"cover_url": "https://cdn.example/ref-cover.jpg"},
        ))
        await s.flush()
        assert await albums.catalog_cover_url(s, album.id) == "https://cdn.example/ref-cover.jpg"
