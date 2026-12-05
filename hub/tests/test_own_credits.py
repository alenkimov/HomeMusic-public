"""An album or a track of one's own (no catalog's record): every name is the person's to put right, and who it is by
is changed in «Исполнители» — an artist the Hub has, or a new one. A catalog's release keeps the catalog's names
(one of them is shown, more may be added) and the catalog's artists."""

from __future__ import annotations

from tests.support import filed_track
from tests.test_flow import env as env  # the fixture
from tests.test_flow import src_mp3 as src_mp3  # its file


async def _own_album() -> tuple[int, list[int]]:
    """«Демки 2019» of «Кирилл»: two tracks of his, one with a guest."""
    from app.db import session_scope
    from app.library import album_names, artists
    from app.matching.normalize import fingerprint
    from app.models.library import Album

    async with session_scope() as s:
        a = Album(uid="own-demo", title="Демки 2019", album_artist="Кирилл")
        s.add(a)
        await s.flush()
        await artists.credit_album(s, a)
        await album_names.add(s, a, "Demo 2019", "file")
        ids = []
        for title, line in (("Ночной трамвай", "Кирилл"), ("Утро", "Кирилл feat. Ваня")):
            t = filed_track(title=title, artist=line, album_id=a.id, path=f"own/{title}.mp3", nd_song_id=f"own-{title}",
                            fingerprint=fingerprint(line, title))
            s.add(t)
            await s.flush()
            await artists.credit_track(s, t)
            ids.append(t.id)
        return a.id, ids


async def test_an_album_of_one_s_own_has_every_name_put_right_and_its_artists_changed(env):
    c = env["client"]
    album_id, (night, morning) = await _own_album()
    info = (await c.get("/api/library/album-edit", params={"album_id": album_id})).json()
    assert info["from_catalog"] is False
    (demo,) = info["names"]
    r = await c.patch(f"/api/library/album-edit/names/{demo['id']}", params={"album_id": album_id}, json={"name": "Demo 2019 (rough)"})
    assert r.status_code == 200, r.text
    assert [n["name"] for n in r.json()["names"]] == ["Demo 2019 (rough)"]

    got = (await c.get(f"/api/library/albums/{album_id}/artists")).json()
    assert ([a["name"] for a in got["artists"]], got["tracks"]) == (["Кирилл"], 2)
    kirill = got["artists"][0]["id"]
    r = await c.put(f"/api/library/albums/{album_id}/artists",
                    json={"artists": [{"id": kirill}, {"name": "Друзья"}], "tracks": True})
    assert r.status_code == 200, r.text
    assert [a["name"] for a in r.json()["artists"]] == ["Кирилл", "Друзья"]
    lines = {t: (await c.get(f"/api/library/tracks/{t}/artists")).json() for t in (night, morning)}
    assert [a["name"] for a in lines[night]["artists"]] == ["Кирилл", "Друзья"]
    assert ([a["name"] for a in lines[morning]["artists"]], [a["name"] for a in lines[morning]["feat"]]) == (
        ["Кирилл", "Друзья"], ["Ваня"])  # the guest stays

    r = await c.put(f"/api/library/tracks/{night}/artists", json={"artists": [{"id": kirill}], "feat": [{"name": "Ваня"}]})
    assert r.status_code == 200, r.text
    info = (await c.get("/api/library/track-edit", params={"track_id": night})).json()
    assert (info["artist"], info["from_catalog"]) == ("Кирилл feat. Ваня", False)


async def test_a_catalog_s_release_keeps_the_catalog_s_names_and_artists(env, monkeypatch):
    from app.catalog import release_records
    from tests.test_release_matches import release

    spotify = release("sp", "album", "Dummy Romance", "Dummy Romance")

    async def get_album(ref, **kwargs):
        return spotify

    async def album_links(release, progress=None):
        return []

    monkeypatch.setattr(release_records, "get_album", get_album)
    monkeypatch.setattr(release_records, "album_links", album_links)
    c = env["client"]
    target = {"ref": spotify.ref}
    assert (await c.get("/api/library/album-edit", params=target)).json()["from_catalog"] is True
    # a name of its own is not made up in the field: added first, then chosen
    r = await c.patch("/api/library/album-edit", params=target, json={"title": "Что угодно"})
    assert r.status_code == 409
    made = (await c.post("/api/library/album-edit/names", params=target, json={"name": "Что угодно"})).json()
    assert (await c.patch("/api/library/album-edit", params=target, json={"title": "Что угодно"})).status_code == 200
    local = {"album_id": made["album_id"]}
    assert (await c.get(f"/api/library/albums/{made['album_id']}/artists")).status_code == 409
    catalog_name = next(n for n in (await c.get("/api/library/album-edit", params=local)).json()["names"] if n["source"] == "catalog")
    assert catalog_name["id"] is None  # nothing to put right of the catalog's


async def test_an_album_of_one_s_own_opened_by_its_address_is_one_s_own(env):
    """The album page opens the window by the album's address (`lib:…`): still the person's to put right."""
    c = env["client"]
    album_id, _ = await _own_album()
    assert (await c.get(f"/api/catalog/album/lib:{album_id}")).status_code == 200  # the registry keeps a release of it
    info = (await c.get("/api/library/album-edit", params={"ref": f"lib:{album_id}"})).json()
    assert (info["album_id"], info["from_catalog"]) == (album_id, False)


async def test_a_catalog_s_song_keeps_its_artists_and_takes_a_co_author_beside_them(env, monkeypatch):
    """«Function» of 6 SENZ, produced by TOPE2DIE (the catalog says only «[Prod. TOPE2DIE]»): TOPE2DIE is added; the
    catalog's 6 SENZ is not taken away nor put after."""
    from app.catalog import track_records
    from app.catalog.models import CatalogTrack

    cat = CatalogTrack(ref="sp:fn", source="sp", id="fn", title="Function", artist="6 SENZ", artists=["6 SENZ"], duration_s=120)

    async def catalog_track(ref):
        return cat if ref == "sp:fn" else None

    monkeypatch.setattr(track_records, "catalog_track", catalog_track)
    c = env["client"]
    tid = (await c.get("/api/library/track-edit", params={"ref": "sp:fn"})).json()["track_id"]
    got = (await c.get(f"/api/library/tracks/{tid}/artists")).json()
    senz = got["artists"][0]["id"]
    assert got["fixed"] == [senz]
    r = await c.put(f"/api/library/tracks/{tid}/artists", json={"artists": [{"name": "TOPE2DIE"}]})
    assert r.status_code == 409  # the catalog's one taken away
    r = await c.put(f"/api/library/tracks/{tid}/artists", json={"artists": [{"name": "TOPE2DIE"}, {"id": senz}]})
    assert r.status_code == 409  # nor put after
    r = await c.put(f"/api/library/tracks/{tid}/artists", json={"artists": [{"id": senz}, {"name": "TOPE2DIE"}]})
    assert r.status_code == 200, r.text
    assert [a["name"] for a in r.json()["artists"]] == ["6 SENZ", "TOPE2DIE"]
    assert (await c.get("/api/library/track-edit", params={"track_id": tid})).json()["artist"] == "6 SENZ, TOPE2DIE"
