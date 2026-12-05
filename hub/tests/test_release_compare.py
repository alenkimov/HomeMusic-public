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
    from app.api import catalog, diag
    from app.catalog import release_matches as rm

    async def album(ref, **kw):
        return COPIES[ref]

    monkeypatch.setattr(catalog, "get_album", album)
    monkeypatch.setattr(rm, "_cover", no_cover)
    db.init_engine()
    try:
        async with db.session_scope() as s:
            out = await diag.releases_compare(a=DZ.ref, b=YM.ref, s=s)
    finally:
        await db.dispose()
    assert out["verdict"] == {"one": True, "rule": "tracklist", "why": "Те же названия и длины треков, близкие даты"}
    assert out["veto"] is None
    assert len(out["track_pairs"]) == 10 and out["a"]["explicit"] is True
