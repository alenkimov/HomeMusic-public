"""Tests that opening a library album (`lib:<id>`) resolves to its full catalog release."""

from __future__ import annotations

from datetime import date
from typing import Literal

import pytest
from sqlalchemy import select

from app.catalog import registry, release_matches, release_records
from app.catalog.models import CatalogAlbum, CatalogTrack
from app.db import session_scope
from app.models.catalog import CatalogRelease, CatalogReleaseRef
from app.models.library import Album, Track


@pytest.mark.asyncio
async def test_multitrack_identical_tracklist_and_date_overrides_different_cover():
    """Distributor re-uploads with different cover art still merge when 3+ tracks match title, duration, and date."""
    def make_album(ref: str, source: Literal["sp", "ym"]) -> CatalogAlbum:
        return CatalogAlbum(
            ref=ref,
            id=ref.split(":", 1)[1],
            source=source,
            title="Середина грустных лет",
            artist="ssshhhiiittt!",
            release_date=date(2018, 8, 4),
            record_type="ep",
            nb_tracks=5,
            cover_url=f"https://example.com/{source}.jpg",
            tracks=[
                CatalogTrack(ref=f"{source}:1", id="1", source=source, title="100% Surf", artist="ssshhhiiittt!", track_no=1, duration_s=173),
                CatalogTrack(ref=f"{source}:2", id="2", source=source, title="Звездные ночи", artist="ssshhhiiittt!", track_no=2, duration_s=266),
                CatalogTrack(ref=f"{source}:3", id="3", source=source, title="Твои друзья", artist="ssshhhiiittt!", track_no=3, duration_s=158),
                CatalogTrack(ref=f"{source}:4", id="4", source=source, title="Детство", artist="ssshhhiiittt!", track_no=4, duration_s=230),
                CatalogTrack(ref=f"{source}:5", id="5", source=source, title="Середина грустных лет", artist="ssshhhiiittt!", track_no=5, duration_s=227),
            ],
        )

    async def different_covers(_a: CatalogAlbum) -> bytes:
        return b"cover-a" if _a.source == "sp" else b"cover-b"

    sp = make_album("sp:542tkZDdkzgqxkxSoVHcFq", "sp")
    ym = make_album("ym:12640884", "ym")
    verdict = await release_matches.same_release(sp, ym, different_covers)
    assert verdict.one is True
    assert verdict.rule == "tracklist"


def test_single_hijack_guard():
    single_local = Album(uid="u1", title="но ты", album_artist="ssshhhiiittt!", release_type="single")
    same_album_local = Album(uid="u2", title="rawlove", album_artist="ssshhhiiittt!", release_type="album")
    full_album = CatalogAlbum(
        ref="sp:raw",
        id="raw",
        source="sp",
        title="rawlove",
        artist="ssshhhiiittt!",
        nb_tracks=14,
        tracks=[
            CatalogTrack(ref="sp:t1", id="t1", source="sp", title="но ты", artist="ssshhhiiittt!", track_no=1),
            CatalogTrack(ref="sp:t2", id="t2", source="sp", title="другая", artist="ssshhhiiittt!", track_no=2),
            CatalogTrack(ref="sp:t3", id="t3", source="sp", title="третья", artist="ssshhhiiittt!", track_no=3),
        ],
    )
    assert registry.is_single_hijack(single_local, 1, full_album) is True
    assert registry.is_single_hijack(same_album_local, 1, full_album) is False
    assert registry.is_single_hijack(single_local, 5, full_album) is False


@pytest.mark.asyncio
async def test_lib_album_resolves_cross_edition_catalog_release_and_skips_1track_single(hub_env, monkeypatch):
    async with session_scope() as s:
        alb = Album(uid="u-mosquit-abode", title="Abode of the Soul", album_artist="Mosquit", year=2020)
        s.add(alb)
        await s.flush()
        # Local library only has track #8 with an old/deleted Spotify album_ref
        tr = Track(
            album_id=alb.id,
            artist="Mosquit",
            title="Cloud",
            album="Abode of the Soul",
            album_artist="Mosquit",
            track_no=8,
            disc_no=1,
            ref="sp:4k66J8ZPHpY9f1g7ULzB7t",
            isrc="FRX282098210",
            fingerprint="mosquit|cloud",
            catalog={"album_ref": "sp:07nfdGPDiZoCjXCZlE6nvW"},
        )
        s.add(tr)

        # A 1-track single of the same name should NOT steal the match for track #8
        single_json = CatalogAlbum(
            ref="sp:single1",
            id="single1",
            source="sp",
            title="Abode of the Soul",
            artist="Mosquit",
            record_type="single",
            release_date=date(2020, 5, 15),
            nb_tracks=1,
            tracks=[CatalogTrack(ref="sp:t0", id="t0", source="sp", title="Abode of the Soul", artist="Mosquit", track_no=1)],
        ).model_dump(mode="json")
        single_rel = CatalogRelease(album_json=single_json)
        s.add(single_rel)
        await s.flush()
        # Production writes album_json on CatalogReleaseRef; the ORM listener derives title_key/is_solo/has_tracks from it.
        s.add(CatalogReleaseRef(ref="sp:single1", release_id=single_rel.id, album_json=single_json))

        # The full 11-track album already exists in catalog_releases under a newer Spotify ref
        full_tracks = [
            CatalogTrack(
                ref="sp:4k66J8ZPHpY9f1g7ULzB7t" if i == 8 else f"sp:t{i}",
                id=f"t{i}",
                source="sp",
                title="Cloud" if i == 8 else f"Track {i}",
                artist="Mosquit",
                track_no=i,
                isrc="FRX282098210" if i == 8 else None,
            )
            for i in range(1, 12)
        ]
        full_json = CatalogAlbum(
            ref="sp:0hbuafPj16KroC2u62jBr2",
            id="0hbuafPj16KroC2u62jBr2",
            source="sp",
            title="Abode of the Soul",
            artist="Mosquit",
            year=2020,
            release_date=date(2020, 5, 15),
            nb_tracks=11,
            tracks=full_tracks,
        ).model_dump(mode="json")
        full_rel = CatalogRelease(album_json=full_json)
        s.add(full_rel)
        await s.flush()
        s.add(CatalogReleaseRef(ref="sp:0hbuafPj16KroC2u62jBr2", release_id=full_rel.id, album_json=full_json))
        await s.commit()

        # Disable live external fetches to verify pure DB resolution
        monkeypatch.setattr(release_records.lookup, "source_available", lambda _ref: False)
        album, _group, row, _refs = await release_records.release_record(s, f"lib:{alb.id}")
        assert row is not None
        assert row.id == full_rel.id
        assert album.tracks is not None
        assert len(album.tracks) == 11

        # Verify remember_library links the album to the full external release rather than creating a stub
        linked = await registry.remember_library(s, alb)
        await s.commit()
        assert linked.id == full_rel.id
        assert linked.album_id == alb.id
        all_for_album = list(await s.scalars(select(CatalogRelease).where(CatalogRelease.album_id == alb.id)))
        assert [r.id for r in all_for_album] == [full_rel.id]
