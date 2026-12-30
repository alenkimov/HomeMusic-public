"""Playlists of the Hub's own (app/playlists.py, app/api/playlists.py): where a song is, tracks without a file in
their places, and the mirror Navidrome gets (app/playlists_mirror.py)."""

from __future__ import annotations

import pytest
from sqlalchemy import select

from app.catalog.models import CatalogTrack
from app.library.navidrome import SubsonicError
from tests.support import tids
from tests.test_plays import add_track
from tests.test_plays import env as env  # the fixture: «Кино — Группа крови» (ndK, dz:100) and «Кто-то — Своё» (ndX)


class FakeNd:
    """Navidrome's playlists, as much of them as the mirror touches."""

    def __init__(self, state: dict):
        self.state = state

    async def aclose(self) -> None:
        pass

    async def get_playlists(self):
        return [{"id": pid, "name": p["name"], "owner": p.get("owner"), "changed": p.get("changed", "t0")}
                for pid, p in self.state["playlists"].items()]

    async def get_playlist(self, pid):
        if pid not in self.state["playlists"]:
            raise SubsonicError(70, "not found")
        p = self.state["playlists"][pid]
        return {"id": pid, "name": p["name"], "coverArt": f"pl-{pid}", "entry": [{"id": x} for x in p["songs"]]}

    async def create_playlist(self, name, song_ids=None):
        self.state["made"] = self.state.get("made", 0) + 1
        pid = f"nd{self.state['made']}"
        self.state["playlists"][pid] = {"name": name, "songs": list(song_ids or [])}
        return {"id": pid, "name": name}

    async def replace_playlist_songs(self, pid, song_ids):
        self.state["playlists"][pid]["songs"] = list(song_ids)
        self.state["writes"] += 1

    async def update_playlist(self, pid, *, name=None, **kw):
        if name:
            self.state["playlists"][pid]["name"] = name

    async def delete_playlist(self, pid):
        self.state["playlists"].pop(pid, None)


@pytest.fixture
def nd(monkeypatch):
    from app import playlists_mirror

    state = {"playlists": {}, "writes": 0}
    monkeypatch.setattr(playlists_mirror, "user_navidrome", lambda user: FakeNd(state))
    return state


async def new_playlist(c, name: str) -> str:
    r = await c.post("/api/playlists", json={"name": name})
    assert r.status_code == 200, r.text
    return r.json()["id"]


async def catalog_track(n: int, title: str) -> int:
    """A track the Hub knows from the catalog and has no file of."""
    from app.db import session_scope
    from app.library import catalog_tracks

    async with session_scope() as s:
        return (await catalog_tracks.of_catalog(s, CatalogTrack(
            ref=f"dz:{n}", source="dz", id=str(n), title=title, artist="Ноунейм", duration_s=180,
            cover_url=f"https://cover/{n}.jpg", album_title="Альбом"))).id


async def test_where_a_song_is_and_changing_it_at_once(env):
    c = env["client"]
    a, b = await new_playlist(c, "Уважаемые"), await new_playlist(c, "JAPAN")
    assert (await c.post(f"/api/playlists/{a}/add", json={"track_ids": await tids("ndK", "ndX")})).json() == {"ok": True, "added": 2}
    (k,) = await tids("ndK")
    r = (await c.get("/api/playlists/of-track", params={"track_id": k})).json()
    assert {x["name"]: (x["has"], x["song_count"]) for x in r} == {"Уважаемые": (True, 2), "JAPAN": (False, 0)}
    assert r[0]["name"] == "Уважаемые"  # adding a track does not rearrange playlists

    r = (await c.post("/api/playlists/membership", json={"track_id": k, "add": [b, b], "remove": [a]})).json()
    assert {x["name"]: x["has"] for x in r} == {"Уважаемые": False, "JAPAN": True}
    await c.post("/api/playlists/membership", json={"track_id": k, "add": [b]})
    assert [t["nd_song_id"] for t in (await c.get(f"/api/playlists/{b}")).json()["tracks"]] == ["ndK"]  # not added twice
    assert (await c.post("/api/playlists/membership", json={"track_id": 999999, "add": [b]})).status_code == 404
    assert (await c.get("/api/playlists/members")).json() == {"track_ids": sorted(await tids("ndK", "ndX"))}


async def test_several_songs_at_once(env):
    c = env["client"]
    await add_track("Третий", "Трек", "ndZ")
    a, b = await new_playlist(c, "Уважаемые"), await new_playlist(c, "JAPAN")
    await c.post(f"/api/playlists/{a}/add", json={"track_ids": await tids("ndK", "ndX")})
    await c.post(f"/api/playlists/{b}/add", json={"track_ids": await tids("ndZ")})
    r = (await c.post("/api/playlists/of-tracks", json={"track_ids": await tids("ndK", "ndX", "ndZ", "nope")})).json()
    assert {x["name"]: x["count"] for x in r} == {"JAPAN": 1, "Уважаемые": 2}
    r = (await c.post("/api/playlists/membership-many",
                      json={"track_ids": await tids("ndK", "ndZ"), "add": [b], "remove": [a]})).json()
    assert {x["name"]: x["count"] for x in r} == {"JAPAN": 2, "Уважаемые": 0}
    assert [t["nd_song_id"] for t in (await c.get(f"/api/playlists/{b}")).json()["tracks"]] == ["ndZ", "ndK"]
    assert [t["nd_song_id"] for t in (await c.get(f"/api/playlists/{a}")).json()["tracks"]] == ["ndX"]


async def test_a_track_without_a_file_stands_in_its_place(env):
    c = env["client"]
    pid = await new_playlist(c, "Дорога")
    waiting = await catalog_track(555, "Ещё не скачан")
    await c.post(f"/api/playlists/{pid}/add", json={"track_ids": await tids("ndK")})
    await c.post(f"/api/playlists/{pid}/add", json={"track_ids": [waiting]})
    await c.post(f"/api/playlists/{pid}/add", json={"track_ids": await tids("ndX")})

    p = (await c.get(f"/api/playlists/{pid}")).json()
    assert (p["song_count"], p["pending_count"]) == (2, 1)
    assert [(t["title"], t["owned"]) for t in p["tracks"]] == [("Группа крови", True), ("Ещё не скачан", False), ("Своё", True)]
    mid = p["tracks"][1]
    assert (mid["ref"], mid["library_track_id"], mid["cover_url"], mid["nd_song_id"]) == ("dz:555", waiting, "https://cover/555.jpg", None)
    assert all(t["added_at"] for t in p["tracks"])
    listed = next(x for x in (await c.get("/api/playlists")).json() if x["id"] == pid)
    assert (listed["song_count"], listed["pending_count"]) == (2, 1)

    # taken out, like any other (a playlist holds a track once: the track is its place)
    assert (await c.post(f"/api/playlists/{pid}/remove", json={"track_ids": [waiting, waiting]})).json() == {"ok": True}
    assert [t["title"] for t in (await c.get(f"/api/playlists/{pid}")).json()["tracks"]] == ["Группа крови", "Своё"]
    assert (await c.post(f"/api/playlists/{pid}/remove", json={"track_ids": []})).status_code == 422
    # put in twice: once
    await c.post(f"/api/playlists/{pid}/add", json={"track_ids": await tids("ndK")})
    assert [t["title"] for t in (await c.get(f"/api/playlists/{pid}")).json()["tracks"]] == ["Группа крови", "Своё"]


async def test_a_playlist_is_renamed_given_a_picture_and_deleted(env):
    import io

    from PIL import Image

    from app.db import session_scope
    from app.events import bus
    from app.models.accounts import User

    c = env["client"]
    async with session_scope() as s:
        uid = (await s.execute(select(User.id).where(User.nd_username == "admin"))).scalar_one()
    heard = bus.subscribe(uid)

    def said() -> bool:
        """The Hub said that this playlist changed (the open pages show it without being asked again)."""
        got = []
        while not heard.empty():
            got.append(heard.get_nowait())
        return any('"event": "library"' in x and '"kind": "playlist"' in x and f'"playlist_id": "{pid}"' in x for x in got)

    pid = await new_playlist(c, "Дорога")
    assert said()
    r = (await c.put(f"/api/playlists/{pid}", json={"name": "  Любимые  дороги "})).json()
    assert said()
    assert r["name"] == "Любимые дороги" and r["cover_url"] is None
    assert (await c.put(f"/api/playlists/{pid}", json={"name": "   "})).status_code in (400, 422)
    assert (await c.put("/api/playlists/99999", json={"name": "x"})).status_code == 404
    assert (await c.get("/api/playlists/not-a-number")).status_code == 404

    png = io.BytesIO()
    Image.new("RGB", (900, 500), "red").save(png, "PNG")
    r = (await c.put(f"/api/playlists/{pid}/cover", files={"file": ("x.png", png.getvalue(), "image/png")})).json()
    assert r["cover_url"].startswith(f"/api/playlists/{pid}/cover?v=") and said()
    got = await c.get(r["cover_url"])
    assert got.headers["content-type"] == "image/jpeg" and Image.open(io.BytesIO(got.content)).size == (500, 500)
    assert (await c.put(f"/api/playlists/{pid}/cover", files={"file": ("x.txt", b"not a picture", "text/plain")})).status_code == 400
    assert (await c.delete(f"/api/playlists/{pid}/cover")).json()["cover_url"] is None and said()
    assert (await c.get(f"/api/playlists/{pid}/cover")).status_code == 404

    assert (await c.delete(f"/api/playlists/{pid}")).json() == {"ok": True} and said()
    bus.unsubscribe(uid, heard)
    assert (await c.get(f"/api/playlists/{pid}")).status_code == 404
    assert (await c.get("/api/playlists")).json() == []


async def test_the_mirror_gets_the_songs_and_what_other_apps_did_comes_back(env, nd):
    from app import playlists
    from app.db import session_scope
    from app.playlists_mirror import mirror

    c = env["client"]
    await add_track("Третий", "Трек", "ndZ")
    pid = int(await new_playlist(c, "Дорога"))
    waiting = await catalog_track(555, "Ещё не скачан")
    await c.post(f"/api/playlists/{pid}/add", json={"track_ids": await tids("ndK")})
    await c.post(f"/api/playlists/{pid}/add", json={"track_ids": [waiting]})
    await c.post(f"/api/playlists/{pid}/add", json={"track_ids": await tids("ndX")})

    await mirror(pid)
    assert nd["playlists"] == {"nd1": {"name": "Дорога", "songs": ["ndK", "ndX"]}}  # only what has a file
    writes = nd["writes"]
    await mirror(pid)
    assert nd["writes"] == writes  # nothing changed: nothing is written

    # another app adds a song and takes one out (its file is on the disk: the listener's doing, not a drive away):
    # both come back, the track without a file stays in its place
    from sqlalchemy import select

    from app.library.layout import library_abs
    from app.models.library import TrackFile

    async with session_scope() as s:
        path = library_abs((await s.execute(select(TrackFile.path).where(TrackFile.nd_song_id == "ndK"))).scalar_one())
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"sound")
    nd["playlists"]["nd1"]["songs"] = ["ndX", "ndZ"]
    await mirror(pid)
    async with session_scope() as s:
        assert [t.title for _, t in await playlists.items(s, pid)] == ["Ещё не скачан", "Своё", "Трек"]
    assert nd["playlists"]["nd1"]["songs"] == ["ndX", "ndZ"]

    # a new name here goes there; a mirror deleted there is made again
    await c.put(f"/api/playlists/{pid}", json={"name": "Путь"})
    await mirror(pid)
    assert nd["playlists"]["nd1"]["name"] == "Путь"
    del nd["playlists"]["nd1"]
    await mirror(pid)
    assert nd["playlists"] == {"nd2": {"name": "Путь", "songs": ["ndX", "ndZ"]}}
    p = (await c.get(f"/api/playlists/{pid}")).json()
    assert p["cover_url"] == "/api/nd/cover/pl-nd2?v=2"  # the picture Navidrome makes of the mirror's albums


async def test_a_track_without_a_file_is_tagged_like_any_other(env):
    """What the whole of 2.0 was started for: a tag on a playlist's track the library has no file of yet."""
    c = env["client"]
    waiting = await catalog_track(555, "Ещё не скачан")
    tag = (await c.post("/api/tags", json={"name": "Пляжный"})).json()["id"]
    r = await c.post("/api/tags/assign", json={"track_ids": [waiting, *await tids("ndK")], "add": [tag], "remove": []})
    assert r.status_code == 200, r.text
    tags = r.json()["map"]
    (k,) = await tids("ndK")
    assert tag in tags[str(waiting)] and tag in tags[str(k)]  # with a file or without: the Hub's id of the track

    # the file arrives: the tag is on the same track, named as before
    from app.db import session_scope
    from app.models.library import TrackFile

    async with session_scope() as s:
        s.add(TrackFile(track_id=waiting, uid="u-555", path="a/555.mp3", nd_song_id="nd555", main=True))
    tags = (await c.get("/api/tags")).json()["map"]
    assert tag in tags[str(waiting)]


async def test_liked_is_a_playlist_and_a_liked_track_without_a_file_is_a_track(env):
    from app import playlists
    from app.db import session_scope

    c = env["client"]
    target = {"ref": "dz:999", "target_data": {"title": "WHAT TO DO?", "artist": "Jackboys", "duration_s": 250,
                                               "cover_url": "https://cover/999.jpg"}}
    assert (await c.post("/api/star", json={"targets": [target]})).status_code == 200
    assert (await c.post("/api/star", json={"song_ids": ["ndK"]})).status_code == 200
    songs = (await c.get("/api/nd/liked")).json()["songs"]
    assert [(x["title"], x["owned"]) for x in songs] == [("Группа крови", True), ("WHAT TO DO?", False)]  # newest on top
    waiting = songs[1]
    assert waiting["library_track_id"] and waiting["cover_url"] == "https://cover/999.jpg" and waiting["added_at"]

    async with session_scope() as s:  # it is the playlist of kind "liked", not something told anew from the journal
        liked = await playlists.liked(s, 1)
        assert [t.title for _, t in await playlists.items(s, liked.id)] == ["Группа крови", "WHAT TO DO?"]
        assert (await playlists.kept(s, 1))[0] == {t.id for _, t in await playlists.items(s, liked.id)}

    tag = (await c.post("/api/tags", json={"name": "На потом"})).json()["id"]
    r = await c.post("/api/tags/assign", json={"track_ids": [waiting["library_track_id"]], "add": [tag], "remove": []})
    assert tag in r.json()["map"][str(waiting["library_track_id"])]

    stars = (await c.get("/api/starred")).json()
    assert (stars["song_ids"], stars["refs"]) == (["ndK"], ["dz:999"])
    assert (await c.post("/api/star", json={"targets": [target], "unstar": True})).status_code == 200
    assert [x["title"] for x in (await c.get("/api/nd/liked")).json()["songs"]] == ["Группа крови"]


async def test_a_track_without_a_file_is_put_into_playlists_like_any_other(env):
    c = env["client"]
    waiting = await catalog_track(555, "Ещё не скачан")
    a, b = await new_playlist(c, "Дорога"), await new_playlist(c, "Вечер")
    r = (await c.post("/api/playlists/membership", json={"track_id": waiting, "add": [a, b]})).json()
    assert {x["name"]: x["has"] for x in r} == {"Дорога": True, "Вечер": True}
    assert {x["name"]: x["has"] for x in (await c.get("/api/playlists/of-track", params={"track_id": waiting})).json()} \
        == {"Дорога": True, "Вечер": True}
    r = (await c.post("/api/playlists/membership-many", json={"track_ids": [waiting, *await tids("ndK")], "add": [], "remove": [b]})).json()
    assert {x["name"]: x["count"] for x in r} == {"Дорога": 1, "Вечер": 0}
    assert (await c.get("/api/playlists/members")).json() == {"track_ids": [waiting]}


async def test_a_like_an_event_and_a_dislike_name_the_track_by_the_hubs_id(env):
    """A page says which track by the Hub's id and nothing else — with a file or without."""
    from sqlalchemy import select

    from app.db import session_scope
    from app.models.plays import PlayEvent

    c = env["client"]
    waiting = await catalog_track(555, "Ещё не скачан")
    (owned,) = await tids("ndK")

    # ♥
    r = await c.post("/api/star", json={"targets": [{"track_id": waiting}, {"track_id": owned}]})
    assert r.status_code == 200, r.text
    stars = (await c.get("/api/starred")).json()
    assert (stars["song_ids"], stars["refs"]) == (["ndK"], ["dz:555"])
    assert {a for x in stars["subjects"] for a in x["aliases"]} >= {f"t:{waiting}", "ref:dz:555", f"t:{owned}", "nd:ndK"}
    assert (await c.post("/api/star", json={"targets": [{"track_id": waiting}], "unstar": True})).status_code == 200
    assert (await c.get("/api/starred")).json()["refs"] == []
    assert (await c.post("/api/star", json={"targets": [{"track_id": 999999}]})).status_code == 404

    # the listening history
    r = await c.post("/api/plays/events", json={"events": [
        {"event_id": "e1", "ts": "2026-01-01T10:00:00Z", "kind": "finish", "track_id": waiting, "client": "pwa"},
        {"event_id": "e2", "ts": "2026-01-01T10:05:00Z", "kind": "finish", "track_id": 999999, "client": "pwa"}]})
    assert r.status_code == 200, r.text
    assert (r.json()["accepted"], [x["event_id"] for x in r.json()["rejected"]]) == (1, ["e2"])
    async with session_scope() as s:
        row = (await s.execute(select(PlayEvent).where(PlayEvent.event_id == "e1"))).scalar_one()
        assert (row.track_id, row.ref, row.nd_song_id) == (waiting, "dz:555", None)

    # «Не нравится»
    r = await c.post("/api/dislikes", json={"track_id": owned, "title": "Группа крови", "artist": "Кино"})
    assert r.status_code == 200, r.text
    assert (r.json()["track_id"], r.json()["nd_song_id"]) == (owned, "ndK")
    assert [x["track_id"] for x in (await c.get("/api/dislikes")).json()] == [owned]
    assert (await c.delete("/api/dislikes", params={"track_id": owned})).json() == {"removed": 1}
    assert (await c.get("/api/dislikes")).json() == []


async def test_a_playlist_asked_again_unchanged_is_not_sent_again(env):
    from sqlalchemy import update

    from app.db import session_scope
    from app.models.library import Track

    c = env["client"]
    pid = await new_playlist(c, "Дорога")
    await c.post(f"/api/playlists/{pid}/add", json={"track_ids": await tids("ndK")})
    first = await c.get(f"/api/playlists/{pid}")
    tag = first.headers["etag"]
    assert first.status_code == 200 and first.headers["cache-control"] == "private, no-cache"

    async def again(tag):
        return await c.get(f"/api/playlists/{pid}", headers={"If-None-Match": tag})

    same = await again(tag)
    assert (same.status_code, same.content, same.headers["etag"]) == (304, b"", tag)
    # what the list shows changed: a track put in it, its name, a track of it
    await c.post(f"/api/playlists/{pid}/add", json={"track_ids": await tids("ndX")})
    r = await again(tag)
    assert r.status_code == 200 and len(r.json()["tracks"]) == 2
    tag = r.headers["etag"]
    await c.put(f"/api/playlists/{pid}", json={"name": "Трасса"})
    r = await again(tag)
    assert r.status_code == 200 and r.json()["name"] == "Трасса"
    tag = r.headers["etag"]
    (k,) = await tids("ndK")
    async with session_scope() as s:
        await s.execute(update(Track).where(Track.id == k).values(title="Группа крови (live)"))
    r = await again(tag)
    assert r.status_code == 200 and r.json()["tracks"][0]["title"] == "Группа крови (live)"
    assert (await again(r.headers["etag"])).status_code == 304


async def test_the_cards_of_some_tracks_are_given_by_their_ids(env):
    c = env["client"]
    k, x = await tids("ndK", "ndX")
    waiting = await catalog_track(556, "Ещё не скачан")
    r = await c.post("/api/tracks/cards", json={"ids": [x, waiting, 999999, k, x]})
    assert r.status_code == 200, r.text
    got = r.json()
    assert [t["library_track_id"] for t in got] == [x, waiting, k]  # in the order asked, once, the unknown left out
    assert [(t["title"], t["owned"]) for t in got] == [("Своё", True), ("Ещё не скачан", False), ("Группа крови", True)]
    playlist = (await c.get(f"/api/playlists/{await new_playlist(c, 'Тот же вид')}")).json()
    assert playlist["tracks"] == []
    pid = await new_playlist(c, "Сверка")
    await c.post(f"/api/playlists/{pid}/add", json={"track_ids": [k]})
    listed = (await c.get(f"/api/playlists/{pid}")).json()["tracks"][0]
    assert {key: v for key, v in listed.items() if key != "added_at"} == {key: v for key, v in got[2].items() if key != "added_at"}
    assert (await c.post("/api/tracks/cards", json={"ids": list(range(2001))})).status_code == 422


async def test_the_mirrors_are_read_again_only_when_navidrome_says_they_changed(env, nd):
    """Now and then the Hub looks at what other apps did to the mirrors: one list of Navidrome's playlists, and only
    those changed there since last seen (or gone, or never made) are read again."""
    from app import playlists_mirror
    from app.db import session_scope
    from app.playlists_mirror import _changed, mirror

    c = env["client"]
    first, second = await new_playlist(c, "Утро"), await new_playlist(c, "Вечер")
    playlists_mirror._seen.clear()
    for pid in (first, second):
        await mirror(int(pid))
    async with session_scope() as s:
        assert set(await _changed(s)) == {int(first), int(second)}  # never seen: both
        assert await _changed(s) == []  # nothing changed since
        nd_first = next(k for k, v in nd["playlists"].items() if v["name"] == "Утро")
        nd["playlists"][nd_first]["changed"] = "t1"  # another app edited it
        assert await _changed(s) == [int(first)]
        nd["playlists"].pop(nd_first)  # deleted there: made again by its mirror
        assert await _changed(s) == [int(first)]


async def test_manual_order_rejects_stale_and_duplicate_edits(env):
    c = env["client"]
    playlist = await new_playlist(c, "Порядок")
    path = f"/api/playlists/{playlist}"
    ids = list(await tids("ndK", "ndX"))
    assert (await c.post(f"{path}/add", json={"track_ids": ids})).status_code == 200
    invalid = {"previous": ids, "track_ids": [ids[0], ids[0]]}
    assert (await c.put(f"{path}/order", json=invalid)).status_code == 422
    body = {"previous": ids, "track_ids": ids[::-1]}
    assert (await c.put(f"{path}/order", json=body)).status_code == 200
    assert (await c.put(f"{path}/order", json=body)).status_code == 409
    assert [t["library_track_id"] for t in (await c.get(path)).json()["tracks"]] == ids[::-1]


async def test_account_accent_palette(env):
    c = env["client"]
    path = "/api/auth/appearance"
    defaults = {
        "accent": "green",
        "custom_accents": [],
        "icon": "plectrum",
        "custom_icons": [],
        "translate_lyrics": True,
        "translate_lang": "ru",
        "translate_mode": "below",
        "translate_skip": [],
        "beat_icon": True,
        "player_card_style": "solid",
        "player_card_unified": False,
        "for_you_style": "cards",
        "seek_preview_style": "tape",
        "dock_lyric": False,
        "pill_wave": False,
        "filter_bar_style": "ribbon",
        "queue_swipe_style": "fly",
        "list_rail_style": "tracks",
        "ui_prefs_synced": False,
    }
    assert (await c.get(path)).json() == defaults
    assert (await c.put(path, json={"accent": "not-a-color"})).status_code == 400
    hex_res = await c.put(path, json={"accent": "#000000"})
    assert hex_res.status_code == 200
    assert hex_res.json()["accent"] == "#000000"
    assert (await c.put(path, json={"accent": "blue"})).status_code == 200
    assert (await c.get(path)).json() == {**defaults, "accent": "blue"}


async def test_existing_album_star_has_library_card(env, monkeypatch):
    from unittest.mock import AsyncMock

    from app.api import stars
    from app.library.cards import cover_url

    nd = AsyncMock()
    nd.get_starred2.return_value = {"album": [{"id": "a1", "name": "Album", "artist": "Artist", "coverArt": "al/a1"}]}
    monkeypatch.setattr(stars, "user_navidrome", lambda user: nd)
    response = await env["client"].get("/api/starred")
    assert response.status_code == 200
    albums = [x for x in response.json()["subjects"] if x["target_type"] == "album"]
    assert len(albums) == 1 and albums[0]["nd_id"] == "a1" and albums[0]["liked"]
    assert albums[0]["target_data"] == {"title": "Album", "artist": "Artist", "cover_url": cover_url("al/a1")}


async def test_manual_playlist_positions(env):
    c = env["client"]
    path = "/api/playlists"

    async def ids():
        return [p["id"] for p in (await c.get(path)).json()]

    existing = await ids()
    a = await new_playlist(c, "Б")
    b = await new_playlist(c, "А")
    before = [*existing, a, b]
    after = [*existing, b, a]
    assert await ids() == before
    for invalid in [[*existing, a, a], [*existing, a, "999999"], [a]]:
        assert (await c.put(path + "/order", json={"previous": before, "playlist_ids": invalid})).status_code == 422
    body = {"previous": before, "playlist_ids": after}
    assert (await c.put(path + "/order", json=body)).status_code == 200
    assert (await c.put(path + "/order", json=body)).status_code == 409
    last = await new_playlist(c, "В")
    assert await ids() == [*after, last]


async def test_independent_playlist_likes_and_pins(env):
    c = env["client"]
    path = "/api/library/marks"
    pid = await new_playlist(c, "Дорога")
    target = {"title": "Дорога", "path": f"/playlist/{pid}"}

    async def switch(action, enabled):
        r = await c.put(path, json={**target, "action": action, "enabled": enabled})
        assert r.status_code == 200, r.text
        return (await c.get(path)).json()

    own = target
    assert (await c.put(path, json={**own, "action": "like", "enabled": True})).status_code == 422
    target = {**own, "path": "/mix"}
    assert (await switch("like", True))[0]["pinned"] is False
    assert (await switch("pin", True))[0]["liked"] is True
    assert (await switch("like", False))[0]["pinned"] is True
    assert await switch("pin", False) == []
    target = own
    await switch("pin", True)
    assert (await c.delete(f"/api/playlists/{pid}")).status_code == 200
    assert (await c.get(path)).json() == []
    assert (await c.put(path, json={**target, "action": "like", "enabled": True})).status_code == 404


async def test_pin_limits_are_independent_and_idempotent(env):
    from app.db import session_scope
    from app.models.base import utcnow
    from app.models.playlists import LibraryMark, Playlist

    c = env["client"]
    pid = await new_playlist(c, "Для проверки")
    async with session_scope() as s:
        uid = (await s.get(Playlist, int(pid))).user_id
        for kind, prefix in [("album", "/album/"), ("playlist", "/spotify/playlist/")]:
            s.add_all(LibraryMark(user_id=uid, path=f"{prefix}{i}", kind=kind, pinned_at=utcnow(),
                                  title="Моя музыка", artist="") for i in range(1, 100))
        await s.commit()

    async def write(target, enabled=True, action="pin"):
        return (await c.put("/api/library/marks", json={"path": target, "title": "Тест", "action": action,
                                                       "enabled": enabled})).status_code

    assert await write("/album/100") == 200
    assert await write("/album/100") == 200
    assert await write("/album/101") == 409
    assert await write(f"/playlist/{pid}") == 200
    assert await write("/spotify/playlist/101") == 409
    assert await write("/spotify/playlist/101", action="like") == 200
    assert await write("/album/100", False) == 200
    assert await write("/lib/album/nd100") == 200
    assert await write("/album/1", action="like") == 422
    assert await write("/more") == 422


async def test_pin_order_per_kind(env):
    c = env["client"]
    path = "/api/library/marks"
    for item in ["/album/a", "/mix", "/album/b"]:
        assert (await c.put(path, json={"path": item, "title": item, "action": "pin", "enabled": True})).status_code == 200
    body = {"kind": "album", "previous": ["/album/b", "/album/a"], "paths": ["/album/a", "/album/b"]}
    assert (await c.put(path + "/order", json={**body, "paths": ["/album/a"] * 2})).status_code == 422
    assert (await c.put(path + "/order", json=body)).status_code == 200
    assert (await c.put(path + "/order", json=body)).status_code == 409
    assert [r["path"] for r in (await c.get(path)).json()] == ["/album/a", "/album/b", "/mix"]
