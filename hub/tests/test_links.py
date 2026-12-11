"""«Поделиться ссылкой»: the service ids imports and mixes have seen become the track's own."""

from __future__ import annotations

import uuid

import httpx
import pytest

from tests.support import app_client, filed_track, offline_respx


@pytest.fixture
async def client(hub_env):
    from app.main import create_app

    app = create_app()
    async with app.router.lifespan_context(app):
        with offline_respx() as mock:
            mock.route(host="navidrome.test").mock(return_value=httpx.Response(200, json={"subsonic-response": {
                "status": "ok", "version": "1.16.1", "user": {"adminRole": True}}}))
            async with app_client(app) as c:
                yield c


async def add_track(nd: str, **kw) -> int:
    from app.db import session_scope
    from app.matching.normalize import fingerprint

    async with session_scope() as s:
        t = filed_track(uid=str(uuid.uuid4()), path=f"Кино/{nd}.mp3", nd_song_id=nd, artist="Кино", title=nd,
                  fingerprint=fingerprint("Кино", nd), **kw)
        s.add(t)
        await s.flush()
        return t.id


async def test_ids_come_from_imports_and_the_source_map_and_stay(client):
    from sqlalchemy import select

    from app.db import session_scope
    from app.imports import import_state
    from app.models.accounts import User
    from app.models.imports import Import, ImportCollection, ImportItem, SourceMap
    from app.models.library import TrackLink

    a = await add_track("a", ref="dz:111", source_url="https://www.youtube.com/watch?v=D3gOdoFWCdY")
    b = await add_track("b", source_url="https://soundcloud.com/x/y")
    await add_track("c", source="hitmoz", source_url="https://ru.hitmoz.org/song/1")
    await add_track("d", source="yandex", source_url="https://music.yandex.ru/album/7/track/8")
    async with session_scope() as s:
        user = (await s.execute(select(User))).scalars().first()
        imp = Import(user_id=user.id, source="spotify", method="link", status="preview")
        s.add(imp)
        await s.flush()
        coll = ImportCollection(import_id=imp.id, kind="playlist", external_id="37i9dQZF1DXcBWIGoYBM5M", title="x")
        s.add(coll)
        await s.flush()
        for ext, track_id in (("4OJV0JNPCQ6M1n6JCtiZ9T", a), ("local:track", b), ("5xAznC0k6LeMwmqA4qXdK3", None)):
            s.add(ImportItem(import_id=imp.id, collection_id=coll.id, external_id=ext, track_id=track_id))
        s.add(SourceMap(source="yandex", kind="track", external_id="138601318", ref="dz:111", match="exact"))
        s.add(SourceMap(source="ytm", kind="track", external_id="3jXiv7C_PVE", ref="dz:111", match="probable"))
        import_id = imp.id

    r = (await client.get("/api/links", params={"nd_song_id": "a"})).json()
    assert [(x["service"], x["url"]) for x in r["links"]] == [
        ("spotify", "https://open.spotify.com/track/4OJV0JNPCQ6M1n6JCtiZ9T"),
        ("yandex", "https://music.yandex.ru/track/138601318"),
        ("deezer", "https://www.deezer.com/track/111"),
        ("youtube", "https://www.youtube.com/watch?v=D3gOdoFWCdY")]
    assert r["links"][1]["title"] == "Яндекс Музыка"
    assert set(r) == {"links", "homemusic"}

    # Local Spotify tracks have no catalog link. External audio pages are still tracked by service.
    r = (await client.get("/api/links", params={"nd_song_id": "b"})).json()
    assert r["links"] == [{"service": "soundcloud", "title": "SoundCloud", "url": "https://soundcloud.com/x/y"}]
    # the page a file was downloaded from is the track's on that service too
    r = (await client.get("/api/links", params={"nd_song_id": "c"})).json()
    assert r["links"] == [{"service": "hitmoz", "title": "hitmoz", "url": "https://ru.hitmoz.org/song/1"}]
    r = (await client.get("/api/links", params={"nd_song_id": "d"})).json()
    assert r["links"] == [{"service": "yandex", "title": "Яндекс Музыка", "url": "https://music.yandex.ru/album/7/track/8"}]

    # a catalog track that is not in the library
    r = (await client.get("/api/links", params={"ref": "dz:999"})).json()
    assert r["links"] == [{"service": "deezer", "title": "Deezer", "url": "https://www.deezer.com/track/999"}]

    # the import goes, the ids stay
    async with session_scope() as s:
        await s.execute(TrackLink.__table__.delete())
        await import_state.remove(s, await s.get(Import, import_id))
    r = (await client.get("/api/links", params={"nd_song_id": "a"})).json()
    assert [x["service"] for x in r["links"]][:2] == ["spotify", "yandex"]


async def test_a_homemusic_link_names_the_track_and_is_found_in_another_library(client, monkeypatch):
    from urllib.parse import parse_qs, urlsplit

    from app.config import get_settings
    from app.db import session_scope
    from app.models.library import TrackLink

    monkeypatch.setenv("PUBLIC_DOMAIN", "music.example.test")
    get_settings.cache_clear()
    try:
        tid = await add_track("Группа крови", ref="dz:100", isrc="RUA1D8700001", album="Группа крови")
        plain = await add_track("Своё")  # an uploaded file: nothing but its names
        async with session_scope() as s:
            s.add(TrackLink(track_id=tid, service="spotify", external_id="spK1234567"))

        r = (await client.get("/api/links", params={"nd_song_id": "Группа крови"})).json()
        url = urlsplit(r["homemusic"])
        assert f"{url.scheme}://{url.netloc}{url.path}" == "https://music.example.test/open"
        assert {k: v[0] for k, v in parse_qs(url.query).items()} == {
            "dz": "100", "isrc": "RUA1D8700001", "sp": "spK1234567", "a": "Кино", "t": "Группа крови", "al": "Группа крови"}
        r = (await client.get("/api/links", params={"nd_song_id": "Своё"})).json()
        assert parse_qs(urlsplit(r["homemusic"]).query) == {"a": ["Кино"], "t": ["Своё"]} and r["links"] == []
        # a catalog track the library has not got: its catalog id is enough
        assert (await client.get("/api/links", params={"ref": "dz:777"})).json()["homemusic"].endswith("/open?dz=777")
    finally:
        monkeypatch.delenv("PUBLIC_DOMAIN", raising=False)
        get_settings.cache_clear()

    # opened here: by the catalog id, the Spotify id, the ISRC, then by the names
    async def found(**q) -> str | None:
        return (await client.get("/api/links/open", params=q)).json()["nd_song_id"]

    assert await found(dz="100") == await found(sp="spK1234567") == await found(isrc="rua1d8700001") == "Группа крови"
    assert await found(a="КИНО", t="своё") == "Своё" and plain
    assert await found(dz="100", a="Кино", t="Своё") == "Группа крови"  # an id outweighs the names

    # not here: the catalog knows it — its album page; or nothing does — the words to search by
    from app.catalog.models import CatalogNotFound, CatalogTrack
    from app.services import svc

    async def get_track(id_):
        if str(id_) != "555":
            raise CatalogNotFound(f"track/{id_}")
        return CatalogTrack(ref="dz:555", source="dz", id="555", title="Пачка сигарет", artist="Кино", album_ref="dz:9")

    monkeypatch.setattr(svc.deezer, "get_track", get_track)
    r = (await client.get("/api/links/open", params={"dz": "555"})).json()
    assert (r["nd_song_id"], r["ref"], r["album_ref"], r["query"]) == (None, "dz:555", "dz:9", "Кино Пачка сигарет")
    r = (await client.get("/api/links/open", params={"dz": "556", "a": "Кто-то", "t": "Что-то"})).json()
    assert (r["nd_song_id"], r["ref"], r["query"]) == (None, None, "Кто-то Что-то")
    assert (await client.get("/api/links/open", params={"dz": "abc"})).status_code == 422

    # a fork without the page: no such links
    monkeypatch.setenv("SHARE_PAGE_URL", "")
    from app.config import get_settings

    get_settings.cache_clear()
    assert (await client.get("/api/links", params={"nd_song_id": "Своё"})).json()["homemusic"] is None
    get_settings.cache_clear()


async def test_track_audience_uses_linked_spotify_recording(client, monkeypatch):
    from app.catalog.models import CatalogTrack
    from app.db import session_scope
    from app.models.library import TrackLink
    from app.services import svc

    spotify_id = "4OJV0JNPCQ6M1n6JCtiZ9T"
    track_id = await add_track("Группа крови", ref="dz:123")
    async with session_scope() as s:
        s.add(TrackLink(track_id=track_id, service="spotify", external_id=spotify_id))

    async def spotify_track(id_):
        assert id_ == spotify_id
        return CatalogTrack(ref=f"sp:{id_}", source="sp", id=id_, title="Группа крови", artist="Кино", spotify_plays=420)

    async def no_recording(*args, **kwargs):
        return None

    monkeypatch.setattr(svc.spotify, "track", spotify_track)
    from app import links

    monkeypatch.setattr(links, "spotify_id", no_recording)
    r = await client.post("/api/links/track-audience", json={"tracks": [
        {"ref": "dz:123", "library_track_id": track_id, "spotify_id": spotify_id, "artist": "Кино", "title": "Группа крови"},
        {"ref": "dz:173", "artist": "Кино", "title": "Перемен"},
    ]})
    assert r.status_code == 200, r.text
    assert r.json() == [{"spotify_plays": 420}, {"spotify_plays": None}]
