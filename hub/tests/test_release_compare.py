"""Two copies of «Любовь и Ракеты, Ч.1» (Deezer, Yandex): the catalogs part on which tracks are explicit while both
say so of the whole album — one release. The diag endpoint says why, rule by rule."""

from __future__ import annotations

import json
from pathlib import Path

from app.catalog.models import CatalogAlbum

COPIES = {k: CatalogAlbum.model_validate(v) for k, v in
          json.loads((Path(__file__).parent / "fixtures" / "release_copies_explicit.json").read_text()).items()}
DZ, YM = COPIES["dz:1145644851"], COPIES["ym:44874492"]


async def no_cover(album):
    return None


async def test_tracks_marked_explicit_by_one_catalog_only_are_one_release():
    from app.catalog import release_matches as rm

    assert rm._tracklist_veto(DZ, YM) is None
    assert (await rm.same_release(DZ, YM, no_cover)).one
    clean = YM.model_copy(update={"explicit": False})  # a clean edition says so of itself: not one
    assert (await rm.same_release(DZ, clean, no_cover)).rule == "explicit"


async def test_the_diag_endpoint_tells_why(hub_env, monkeypatch):
    from app import db
    from app.api import diag
    from app.catalog import release_matches as rm
    from app.catalog import release_records

    async def album(ref, **kw):
        return COPIES[ref]

    monkeypatch.setattr(release_records, "get_album", album)
    monkeypatch.setattr(rm, "cover_of", no_cover)
    db.init_engine()
    try:
        async with db.session_scope() as s:
            out = await diag.releases_compare(a=DZ.ref, b=YM.ref, s=s)
    finally:
        await db.dispose()
    assert out["verdict"] == {"one": True, "rule": "tracklist", "why": "Те же названия и длины треков, близкие даты"}
    assert out["veto"] is None
    assert len(out["track_pairs"]) == 10 and out["a"]["explicit"] is True


def _single(source, id_, title, songs, *, tracks=True, upc=None):
    from datetime import date

    from app.catalog.models import CatalogTrack

    ref = f"{source}:{id_}"
    listed = [CatalogTrack(source=source, id=f"{id_}-{i}", ref=f"{ref}-{i}", title=song, artist="Ayatsuno Yuni",
                           album_ref=ref, duration_s=80, track_no=i) for i, song in enumerate(songs, 1)]
    return CatalogAlbum(source=source, id=id_, ref=ref, title=title, artist="Ayatsuno Yuni", artist_ref=f"{source}:a",
                        record_type="single", release_date=date(2026, 11, 20), nb_tracks=len(songs),
                        tracks=listed if tracks else [], upc=upc)


SONGS = ["A Tiny Miracle (Tiger Coming In Season 2 Opening Theme)",
         "A Tiny Miracle (Tiger Coming In Season 2 Opening Theme) (Inst.)"]


async def test_a_catalog_s_soundtrack_mark_is_no_other_edition():
    from app.catalog import release_matches as rm

    deezer = _single("dz", "1148919601", "Animation 'Tiger Coming In Season 2' Opening Theme", SONGS, upc="8800431001162")
    spotify = _single("sp", "3mtnkZYu", "Animation 'Tiger Coming In Season 2' Opening Theme (Soundtrack)", SONGS)
    verdict = await rm.same_release(deezer, spotify, no_cover)
    assert verdict.one, verdict


async def test_a_copy_given_without_its_tracklist_is_compared_with_the_one_it_asks_for(hub_env, monkeypatch):
    """Yandex lists «Sensitive» on its artist's page without its tracks: the nightly look asks for them once a copy
    of the same name waits to be compared with it, keeps them, and the two are one."""
    from app import db
    from app.catalog import release_consolidation, release_records

    spotify = _single("sp", "1vdX", "Sensitive", ["Sensitive"])
    listed = _single("ym", "45355897", "Sensitive", ["Sensitive"], tracks=False)
    asked = []

    async def album(ref, **kw):
        asked.append(ref)
        return _single("ym", "45355897", "Sensitive", ["Sensitive"])

    monkeypatch.setattr(release_records, "get_album", album)
    db.init_engine()
    try:
        async with db.session_scope() as s:
            pairs = await release_consolidation.consolidation_pairs(s, {1: [spotify], 2: [listed]})
    finally:
        await db.dispose()
    assert asked == ["ym:45355897"]
    assert [(a.ref, b.ref) for a, b in pairs] == [("sp:1vdX", "ym:45355897")]


async def test_yandex_album_matches_spotify_ep_and_music_avatars_cdn_is_allowed(hub_env, monkeypatch):
    """Yandex Music has no EP type, so a 4-track EP appears as «album» there and serves covers from
    music-avatars.music.yandex.net: both are accepted when matching against Spotify/Deezer EPs."""
    from datetime import date

    from app import covers, db
    from app.catalog import release_consolidation
    from app.catalog import release_matches as rm
    from app.catalog.models import CatalogTrack

    assert covers.allowed("https://music-avatars.music.yandex.net/get-music-content/16154377/c0cc310b.a.39032050-1/200x200")

    def ep(source, id_, record_type, first_title):
        ref = f"{source}:{id_}"
        songs = [(first_title, 133), ("SUPADOPA", 152), ("BBiJilGe", 141), ("CHEWING LUV", 179)]
        tracks = [CatalogTrack(source=source, id=f"{id_}-{i}", ref=f"{ref}-{i}", title=t, artist="Ayatsuno Yuni",
                               album_ref=ref, duration_s=d, track_no=i) for i, (t, d) in enumerate(songs, 1)]
        return CatalogAlbum(source=source, id=id_, ref=ref, title="MAKEMESUPERSAD", artist="Ayatsuno Yuni",
                            artist_ref=f"{source}:a", record_type=record_type, release_date=date(2025, 11, 12),
                            nb_tracks=4, tracks=tracks)

    sp = ep("sp", "3NNTx", "ep", "How to be mine")
    ym = ep("ym", "39032050", "album", "내꺼 하는 법 (How to be mine)")
    dz_album = ep("dz", "999", "album", "How to be mine")

    async def same_cover(_album):
        return bytes([120] * 768)

    verdict = await rm.same_release(sp, ym, same_cover)
    assert verdict.one and verdict.rule == "cover", verdict
    # Non-Yandex album vs EP is still vetoed.
    assert (await rm.same_release(sp, dz_album, same_cover)).rule == "kind"

    monkeypatch.setattr(rm, "kept_cover", same_cover)
    db.init_engine()
    try:
        async with db.session_scope() as s:
            pairs = await release_consolidation.consolidation_pairs(s, {1: [sp], 2: [ym]})
    finally:
        await db.dispose()
    assert [(a.ref, b.ref) for a, b in pairs] == [("sp:3NNTx", "ym:39032050")]
