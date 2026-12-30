"""The Hub as a Subsonic server (`/rest`): calls go on to Navidrome as they came; a search gets the catalog's songs
after the library's, and such a song plays, shows and is kept through the Hub."""

from __future__ import annotations

import hashlib
from types import SimpleNamespace

import httpx
import pytest
from sqlalchemy import select

from tests.support import FakeDeezer, app_client, offline_respx

AUTH = {"u": "admin", "p": "adminpw", "v": "1.16.1", "c": "test"}
LIB_SONG = {"id": "nd1", "title": "Звезда по имени Солнце", "artist": "Кино", "isDir": False}


@pytest.fixture
async def env(hub_env):
    from app.main import create_app
    from app.services import svc

    calls: list[tuple[str, str, dict]] = []

    def navidrome(request: httpx.Request) -> httpx.Response:
        ep = request.url.path.rsplit("/", 1)[-1]
        params = dict(request.url.params) or dict(httpx.QueryParams(request.content.decode()))
        calls.append((request.method, ep, params))
        ok = {"status": "ok", "version": "1.16.1", "type": "navidrome"}
        if ep == "getUser":
            return httpx.Response(200, json={"subsonic-response": {**ok, "user": {"adminRole": True}}})
        if ep == "search3":
            return httpx.Response(200, json={"subsonic-response": {**ok, "searchResult3": {"song": [LIB_SONG]}}})
        if ep == "stream":
            return httpx.Response(206, content=b"abc", headers={"content-type": "audio/flac", "content-range": "bytes 0-2/9",
                                                                 "x-secret": "no"})
        return httpx.Response(200, json={"subsonic-response": ok})

    app = create_app()
    async with app.router.lifespan_context(app):
        svc.deezer = FakeDeezer(cover_url="https://covers.test/big.jpg")
        with offline_respx() as mock:
            mock.route(host="navidrome.test").mock(side_effect=navidrome)
            mock.get("https://covers.test/big.jpg").mock(return_value=httpx.Response(200, content=b"jpg", headers={
                "content-type": "image/jpeg"}))
            async with app_client(app) as client:
                calls.clear()
                yield {"client": client, "calls": calls, "mock": mock}


def ext(ref: str = "dz:100", kind: str = "s") -> str:
    from app.api.subsonic import ext_id

    return ext_id(ref, kind)


def test_ids_of_catalog_songs_are_told_from_the_library():
    from app.api.subsonic import ext_of, ext_ref

    assert ext_ref(ext("dz:100")) == "dz:100" and ext("dz:100").startswith("hms-")
    assert ext_ref("nd1") is None and ext_ref("hms-!!!") is None and ext_ref(None) is None
    # the same ref is a song, an album or an artist: the id says which
    assert ext_of(ext("dz:10", "a")) == ("a", "dz:10") and ext_of(ext("dz:1", "r")) == ("r", "dz:1")
    assert ext_ref(ext("dz:10", "a")) is None and ext_ref(ext("dz:10", "a"), "a") == "dz:10"


async def test_calls_go_on_to_navidrome_as_they_came(env):
    c = env["client"]
    r = await c.get("/rest/ping.view", params={**AUTH, "f": "json"})
    assert r.json()["subsonic-response"]["type"] == "navidrome"  # Navidrome's own answer, untouched
    assert env["calls"] == [("GET", "ping", {**AUTH, "f": "json"})]

    r = await c.get("/rest/stream", params={**AUTH, "id": "nd1"}, headers={"range": "bytes=0-2"})
    assert r.status_code == 206 and r.content == b"abc" and r.headers["content-range"] == "bytes 0-2/9"
    assert r.headers["content-type"] == "audio/flac" and "x-secret" not in r.headers

    r = await c.post("/rest/scrobble", data={**AUTH, "id": "nd1"})  # a form goes on as a form
    assert r.status_code == 200 and env["calls"][-1] == ("POST", "scrobble", {**AUTH, "id": "nd1"})


async def test_a_wrong_sign_in_goes_no_further_and_is_counted(env):
    from app import guard

    guard._wrong.clear()
    c = env["client"]
    wrong = {**AUTH, "p": "wrong", "f": "json"}
    for _ in range(guard.PER_NAME):
        r = (await c.get("/rest/ping", params=wrong)).json()["subsonic-response"]
        assert (r["status"], r["error"]["code"], r["type"]) == ("failed", 40, "homemusic")  # the Hub's answer, not Navidrome's
    # past the limit the right password waits too — and an account the Hub does not know never gets in
    assert (await c.get("/rest/ping", params={**AUTH, "f": "json"})).json()["subsonic-response"]["error"]["message"] == guard.WAIT
    r = (await c.get("/rest/ping", params={"u": "nobody", "p": "x", "f": "json"})).json()["subsonic-response"]
    assert r["error"]["message"] == "Wrong username or password"
    assert (await c.get("/rest/ping", params={"f": "json"})).json()["subsonic-response"]["status"] == "failed"  # no sign-in
    guard._wrong.clear()
    assert (await c.get("/rest/ping", params={**AUTH, "f": "json"})).json()["subsonic-response"]["status"] == "ok"


async def test_search_adds_the_catalog_after_the_library(env):
    c = env["client"]
    r = await c.get("/rest/search3", params={**AUTH, "f": "json", "query": "кино", "songCount": "5"})
    songs = r.json()["subsonic-response"]["searchResult3"]["song"]
    assert songs[0] == LIB_SONG and songs[1]["id"] == ext() and songs[1]["title"] == "Группа крови"
    assert songs[1]["coverArt"] == ext() and songs[1]["duration"] == 245 and len(songs) == 6
    assert songs[1]["albumId"] == ext("dz:10", "a")
    albums = r.json()["subsonic-response"]["searchResult3"]["album"]
    assert albums == [{"id": ext("dz:10", "a"), "name": "Группа крови", "artist": "Кино", "coverArt": ext("dz:10", "a"),
                       "songCount": 1, "duration": 245, "year": 1988}]

    # XML is what an app gets unless it asks for JSON
    r = await c.get("/rest/search3.view", params={**AUTH, "query": "кино"})
    assert r.headers["content-type"].startswith("application/xml")
    assert f'<song id="{ext()}"' in r.text and 'title="Группа крови"' in r.text and '<song id="nd1"' in r.text

    # the Subsonic token is checked against the password the Hub keeps
    salt = "abc123"
    token = {"u": "admin", "t": hashlib.md5(("adminpw" + salt).encode()).hexdigest(), "s": salt}
    r = await c.get("/rest/search3", params={**token, "f": "json", "query": "кино"})
    assert len(r.json()["subsonic-response"]["searchResult3"]["song"]) > 1

    # an app copying the whole library (an empty query) or asking for a later page: the library alone
    for extra in ({"query": '""'}, {"query": "кино", "songOffset": "20"}):
        r = await c.get("/rest/search3", params={**AUTH, "f": "json", **extra})
        assert r.json()["subsonic-response"]["searchResult3"]["song"] == [LIB_SONG], extra
    # not the Hub's password: no answer at all
    r = await c.get("/rest/search3", params={**AUTH, "f": "json", "query": "кино", "p": "wrong"})
    assert r.json()["subsonic-response"]["error"]["code"] == 40


async def test_a_catalog_song_shows_plays_and_is_kept(env, monkeypatch):
    from app import listen
    from app.db import session_scope
    from app.listen import state
    from app.models.downloads import DownloadBatch
    from app.models.playlists import Playlist
    from app.models.system import Job

    c = env["client"]
    r = await c.get("/rest/getSong", params={**AUTH, "f": "json", "id": ext()})
    assert r.json()["subsonic-response"]["song"]["title"] == "Группа крови"
    r = await c.get("/rest/getCoverArt", params={**AUTH, "id": ext(), "size": "600"})
    assert r.content == b"jpg" and r.headers["content-type"] == "image/jpeg"

    asked: list = []

    async def open_media(ref, rng, **_):
        asked.append((ref, rng))

        async def body():
            yield b"mp3"

        return state.Media(choice=SimpleNamespace(kind="full"), body=body(), status=206, media_type="audio/mpeg",
                            headers={"content-range": "bytes 0-2/3"})

    monkeypatch.setattr(listen, "open_media", open_media)
    r = await c.get("/rest/stream.view", params={**AUTH, "id": ext()}, headers={"range": "bytes=0-"})
    assert r.status_code == 206 and r.content == b"mp3" and asked == [("dz:100", "bytes=0-")]
    assert not [x for x in env["calls"] if x[1] == "stream"]  # Navidrome was not asked for it

    # ♥: «Любимое» gets it and it is downloaded; the library's own song of the same call goes on to Navidrome
    r = await c.get("/rest/star", params=[*AUTH.items(), ("f", "json"), ("id", ext()), ("id", "nd1")])
    assert r.json()["subsonic-response"]["status"] == "ok"
    assert env["calls"][-1] == ("GET", "star", {**AUTH, "f": "json", "id": "nd1"})
    async with session_scope() as s:
        batch = (await s.execute(select(DownloadBatch))).scalar_one()
        liked = (await s.execute(select(Playlist).where(Playlist.kind == "liked"))).scalar_one()
        assert batch.target_playlist_id == str(liked.id)
        job = (await s.execute(select(Job).where(Job.kind == "expand_batch"))).scalar_one()
        assert job.payload_json["track_refs"] == ["dz:100"]

    # what a catalog song cannot have is an empty answer, not an error; the rest says what to do
    r = await c.get("/rest/getLyricsBySongId", params={**AUTH, "f": "json", "id": ext()})
    assert r.json()["subsonic-response"] == {"status": "ok", "version": "1.16.1", "type": "homemusic", "openSubsonic": True, "lyricsList": {}}
    r = await c.get("/rest/updatePlaylist", params={**AUTH, "f": "json", "playlistId": "p1", "songIdToAdd": ext()})
    assert r.json()["subsonic-response"]["error"]["code"] == 70
    r = await c.get("/rest/stream", params={**AUTH, "p": "wrong", "f": "json", "id": ext()})
    assert r.json()["subsonic-response"]["error"]["code"] == 40


@pytest.mark.parametrize("source", ["sp", "ym"])
async def test_track_card_and_cover_work_with_empty_catalog_caches(env, monkeypatch, source):
    from collections import OrderedDict
    from unittest.mock import AsyncMock

    from app.api import subsonic
    from app.catalog.models import CatalogAlbum, CatalogTrack
    from app.services import svc

    cover_url = "https://covers.test/big.jpg"
    track = CatalogTrack(ref=f"{source}:1", source=source, id="1", title="Песня", artist="Артист",
                         album_ref=f"{source}:2", cover_url=cover_url if source == "sp" else None)
    release = CatalogAlbum(ref=f"{source}:2", source=source, id="2", title="Альбом", artist=track.artist,
                           cover_url=cover_url)
    get_track = AsyncMock(return_value=track)
    get_album = AsyncMock(return_value=release)
    monkeypatch.setattr(svc, "deezer", None)
    if source == "sp":
        monkeypatch.setattr(svc, "spotify", SimpleNamespace(track=get_track, album=get_album, aclose=AsyncMock()))
    else:
        monkeypatch.setattr(svc, "yandex", SimpleNamespace(get_track=get_track, get_album=get_album))
    monkeypatch.setattr(subsonic, "_known", OrderedDict())
    monkeypatch.setattr(subsonic, "_albums", OrderedDict())
    params = {**AUTH, "id": ext(track.ref)}

    r = await env["client"].get("/rest/getCoverArt", params=params)
    assert r.status_code == 200 and r.content == b"jpg"
    get_track.assert_awaited_once_with("1")
    if source == "ym":
        get_album.assert_awaited_once_with("2")

    subsonic._known.clear()
    r = await env["client"].get("/rest/getSong", params={**params, "f": "json"})
    assert r.json()["subsonic-response"]["song"]["title"] == track.title
    assert get_track.await_count == 2


async def test_hitmoz_track_card_and_cover_use_its_song_page(env, monkeypatch):
    from collections import OrderedDict
    from pathlib import Path
    from unittest.mock import AsyncMock

    from app.api import subsonic
    from app.services import svc

    html = (Path(__file__).parent / "fixtures" / "hitmoz" / "track_kino.html").read_text(encoding="utf-8")
    fetch = AsyncMock(return_value=(html, "https://ru.hitmoz.org"))
    monkeypatch.setattr(svc.hitmoz_catalog.provider, "fetch_page", fetch)
    monkeypatch.setattr(subsonic, "_known", OrderedDict())
    cover = env["mock"].get("https://statcore.hitmcdn.com/cover/8e4/70d/244792.jpg").mock(
        return_value=httpx.Response(200, content=b"hitmoz-cover", headers={"content-type": "image/jpeg"}),
    )
    params = {**AUTH, "id": ext("hm:79436285")}

    r = await env["client"].get("/rest/getCoverArt", params=params)
    assert r.status_code == 200 and r.content == b"hitmoz-cover" and cover.called
    subsonic._known.clear()
    r = await env["client"].get("/rest/getSong", params={**params, "f": "json"})
    assert r.json()["subsonic-response"]["song"]["title"] == "Группа крови"
    fetch.assert_awaited_once_with("/song/79436285")


async def test_a_catalog_album_opens_with_its_tracks_and_is_kept(env):
    from app.api.subsonic import artist
    from app.catalog.models import CatalogArtist
    from app.db import session_scope
    from app.models.system import Job

    c = env["client"]
    r = await c.get("/rest/getAlbum", params={**AUTH, "f": "json", "id": ext("dz:10", "a")})
    got = r.json()["subsonic-response"]["album"]
    assert (got["name"], got["artist"], got["songCount"]) == ("Группа крови", "Кино", 1)
    assert got["song"][0]["id"] == ext() and got["song"][0]["title"] == "Группа крови"
    r = await c.get("/rest/getCoverArt", params={**AUTH, "id": ext("dz:10", "a")})
    assert r.content == b"jpg"

    # ♥ of the album: it is downloaded whole
    r = await c.get("/rest/star", params={**AUTH, "f": "json", "albumId": ext("dz:10", "a")})
    assert r.json()["subsonic-response"]["status"] == "ok"
    async with session_scope() as s:
        job = (await s.execute(select(Job).where(Job.kind == "expand_batch"))).scalar_one()
        assert job.payload_json["album_refs"] == ["dz:10"] and job.payload_json["track_refs"] == []

    assert artist(CatalogArtist(ref="dz:1", source="dz", id="1", name="Кино", nb_albums=12)) == {
        "id": ext("dz:1", "r"), "name": "Кино", "coverArt": ext("dz:1", "r"), "albumCount": 12}
    r = await c.get("/rest/getArtistInfo2", params={**AUTH, "f": "json", "id": ext("dz:1", "r")})
    assert r.json()["subsonic-response"]["artistInfo2"] == {}


async def test_the_whole_discography_of_an_artist(env, monkeypatch):
    """`/api/catalog/artist/<ref>/discography`: every release with its tracks, newest first."""
    from datetime import date

    from app.catalog.models import ArtistPage, CatalogArtist
    from app.errors import ExternalError
    from app.services import svc

    base = svc.deezer.album.model_copy(update={"ref": "ym:10", "source": "ym", "id": "10", "artist_ref": "ym:1",
                                                "tracks": [t.model_copy(update={"ref": "ym:100", "source": "ym", "id": "100"})
                                                           for t in svc.deezer.album.tracks or []]})
    old = base.model_copy(update={"ref": "ym:11", "id": "11", "title": "Раньше", "release_date": date(1986, 1, 1),
                                  "tracks": None})
    asked: list[str] = []

    class FakeYm:
        async def get_artist(self, id_):
            return ArtistPage(artist=CatalogArtist(ref="ym:1", source="ym", id="1", name="Кино"),
                              albums=[old, base.model_copy(update={"tracks": None})])

        async def get_album(self, id_):
            asked.append(str(id_))
            if str(id_) == "11":
                raise ExternalError("the catalog does not give it")
            return base

    monkeypatch.setattr(svc, "yandex", FakeYm())
    monkeypatch.setattr(svc, "spotify", None)
    monkeypatch.setattr(svc, "musicbrainz", None)
    got = (await env["client"].get("/api/catalog/artist/ym:1/discography")).json()
    assert got["artist"]["name"] == "Кино" and sorted(asked) == ["10", "11"]
    assert [(a["title"], [t["title"] for t in a["tracks"] or []]) for a in got["albums"]] == [
        ("Группа крови", ["Группа крови"]), ("Раньше", [])]  # newest first; the one without tracks comes without them


async def test_opensubsonic_extensions_in_json_and_xml(env):
    c = env["client"]
    r_json = await c.get("/rest/getOpenSubsonicExtensions", params={**AUTH, "f": "json"})
    body = r_json.json()["subsonic-response"]
    assert body["status"] == "ok" and body["openSubsonic"] is True
    names = {e["name"]: e["versions"] for e in body["openSubsonicExtensions"]}
    assert names == {"formPost": [1], "songLyrics": [1], "sonicSimilarity": [1]}

    r_xml = await c.get("/rest/getOpenSubsonicExtensions.view", params=AUTH)
    assert r_xml.headers["content-type"].startswith("application/xml")
    assert '<openSubsonicExtensions name="sonicSimilarity"><versions>1</versions></openSubsonicExtensions>' in r_xml.text
    assert not [x for x in env["calls"] if x[1] == "getOpenSubsonicExtensions"]


async def test_similar_songs_uses_audio_nn_and_falls_back_cleanly(env, monkeypatch):
    from app.catalog.models import CatalogTrack
    from app.mixes import context_seed, embedder

    c = env["client"]
    nn_track = CatalogTrack(ref="dz:200", source="dz", id="200", title="Перемен", artist="Кино", artists=["Кино"], duration_s=295)
    calls: list[tuple[list[str], int]] = []

    async def fake_nn(seed_keys, *, exclude_keys=None, limit=50, **_kw):
        calls.append((list(seed_keys), limit))
        return [nn_track], None

    monkeypatch.setattr(embedder, "configured", lambda: True)
    monkeypatch.setattr(context_seed, "library_audio_nn", fake_nn)

    r_cat = await c.get("/rest/getSimilarSongs2", params={**AUTH, "f": "json", "id": ext("dz:100"), "count": "10"})
    songs = r_cat.json()["subsonic-response"]["similarSongs2"]["song"]
    assert len(songs) == 1 and songs[0]["id"] == ext("dz:200") and songs[0]["title"] == "Перемен"
    assert calls[0] == (["dz:100"], 10)

    r_nd = await c.get("/rest/getSimilarSongs", params={**AUTH, "f": "json", "id": "nd1", "count": "5"})
    songs_nd = r_nd.json()["subsonic-response"]["similarSongs"]["song"]
    assert len(songs_nd) == 1 and songs_nd[0]["title"] == "Перемен"
    assert calls[1] == (["nd:nd1"], 5)

    # When embedder is off and id is Navidrome's, pass through to Navidrome.
    monkeypatch.setattr(embedder, "configured", lambda: False)
    r_pass = await c.get("/rest/getSimilarSongs2", params={**AUTH, "f": "json", "id": "nd1"})
    assert r_pass.status_code == 200 and env["calls"][-1][1] == "getSimilarSongs2"


async def test_artist_info2_returns_images_and_similar_for_catalog_artist(env, monkeypatch):
    from app.catalog import artist_page
    from app.catalog.models import ArtistPage, CatalogArtist
    from app.services import svc

    async def fake_page(ref):
        return ArtistPage(
            artist=CatalogArtist(
                ref=ref, source="ym", id="55", name="Кино",
                picture_url="https://covers.test/artist_big.jpg",
                picture_small_url="https://covers.test/artist_small.jpg",
            ),
        )

    async def fake_similar(ident):
        assert ident == "55"
        return [CatalogArtist(ref="ym:77", source="ym", id="77", name="Алиса", nb_albums=10)]

    monkeypatch.setattr(artist_page, "get_artist_page", fake_page)
    monkeypatch.setattr(svc, "yandex", SimpleNamespace(similar=fake_similar))

    r = await env["client"].get("/rest/getArtistInfo2", params={**AUTH, "f": "json", "id": ext("ym:55", "r")})
    info = r.json()["subsonic-response"]["artistInfo2"]
    assert info["smallImageUrl"] == "https://covers.test/artist_small.jpg"
    assert info["largeImageUrl"] == "https://covers.test/artist_big.jpg"
    assert info["similarArtist"] == [{"id": ext("ym:77", "r"), "name": "Алиса", "coverArt": ext("ym:77", "r"), "albumCount": 10}]


async def test_wave_virtual_playlist_appears_and_resolves_tracks(env, monkeypatch):
    from app.catalog.models import CatalogTrack
    from app.mixes import candidates, wave_picking

    async def fake_reserve(_s, _user, limit, _exclude, session_id=None):
        return [
            candidates.Cand(
                track=CatalogTrack(ref="dz:100", source="dz", id="100", title="Группа крови", artist="Кино", duration_s=245),
                nd_song_id="nd-owned-1",
            ),
            candidates.Cand(
                track=CatalogTrack(ref="dz:200", source="dz", id="200", title="Кукушка", artist="Кино", duration_s=310),
            ),
        ][:limit]

    monkeypatch.setattr(wave_picking, "reserve", fake_reserve)
    c = env["client"]

    r_lists = await c.get("/rest/getPlaylists", params={**AUTH, "f": "json"})
    pl_ids = [p["id"] for p in r_lists.json()["subsonic-response"]["playlists"]["playlist"]]
    assert "hmw-wave" in pl_ids

    r_wave = await c.get("/rest/getPlaylist", params={**AUTH, "f": "json", "id": "hmw-wave"})
    pl = r_wave.json()["subsonic-response"]["playlist"]
    assert pl["id"] == "hmw-wave" and pl["name"] == "Моя волна" and pl["songCount"] == 2
    assert [e["id"] for e in pl["entry"]] == [ext("dz:100"), ext("dz:200")]


async def test_scrobble_records_play_event_for_library_and_catalog_tracks(env):
    from app.db import session_scope
    from app.models.plays import PlayEvent

    c = env["client"]
    t_ms = "1798600000000"
    r1 = await c.post("/rest/scrobble", data={**AUTH, "f": "json", "id": "nd1", "time": t_ms})
    assert r1.status_code == 200 and env["calls"][-1][1] == "scrobble"

    # Retrying the same scrobble timestamp deduplicates cleanly; catalog scrobble stays off Navidrome.
    r2 = await c.post("/rest/scrobble", data={**AUTH, "f": "json", "id": "nd1", "time": t_ms})
    assert r2.status_code == 200
    r3 = await c.post("/rest/scrobble", data={**AUTH, "f": "json", "id": ext("dz:100"), "time": "1798600100000"})
    assert r3.status_code == 200 and env["calls"][-1][2].get("id") == "nd1"

    # submission=false is a "now playing" ping, not a finished PlayEvent.
    r4 = await c.post("/rest/scrobble", data={**AUTH, "f": "json", "id": ext("dz:200"), "submission": "false"})
    assert r4.status_code == 200

    async with session_scope() as s:
        events = list((await s.execute(select(PlayEvent).where(PlayEvent.context == "subsonic"))).scalars())
    assert len(events) == 2
    assert {(e.nd_song_id, e.ref, e.kind, e.client) for e in events} == {
        ("nd1", None, "finish", "subsonic:test"),
        (None, "dz:100", "finish", "subsonic:test"),
    }
