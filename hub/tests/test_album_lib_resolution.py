"""Tests that opening a library album (`lib:<id>`) resolves to its full catalog release."""

from __future__ import annotations

import pytest
from sqlalchemy import select

from app.catalog import registry, release_records
from app.catalog.models import CatalogAlbum, CatalogTrack
from app.db import session_scope
from app.models.catalog import CatalogRelease, CatalogReleaseRef
from app.models.library import Album, Track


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
            nb_tracks=1,
            tracks=[CatalogTrack(ref="sp:t0", id="t0", source="sp", title="Abode of the Soul", artist="Mosquit", track_no=1)],
        ).model_dump(mode="json")
        single_rel = CatalogRelease(album_json=single_json)
        s.add(single_rel)
        await s.flush()
        s.add(CatalogReleaseRef(ref="sp:single1", release_id=single_rel.id, title_key="abode of the soul", is_solo=True, has_tracks=True))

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
            nb_tracks=11,
            tracks=full_tracks,
        ).model_dump(mode="json")
        full_rel = CatalogRelease(album_json=full_json)
        s.add(full_rel)
        await s.flush()
        s.add(CatalogReleaseRef(ref="sp:0hbuafPj16KroC2u62jBr2", release_id=full_rel.id, title_key="abode of the soul", is_solo=True, has_tracks=True))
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
