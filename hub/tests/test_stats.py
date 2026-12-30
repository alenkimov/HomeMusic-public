"""«Статистика»: the tops of a period, the «Прослушивания» numbers, the history of Spotify.

The library has «Кино — Группа крови» (dz:100, "ndK", Spotify id "spK", genre Rock) and «Кто-то — Своё» ("ndX").
"""

from __future__ import annotations

import io
import json
import zipfile
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from tests.test_plays import add_track, ev, post
from tests.test_plays import env as env  # the fixture


@pytest.fixture
async def c(env):
    from app import tags
    from app.db import session_scope
    from app.models.library import Track, TrackLink

    async with session_scope() as s:
        t = (await s.execute(select(Track).where(Track.nd_song_id == "ndK"))).scalar_one()
        t.genre_sources, t.album = {"spotify": ["Rock"]}, "Группа крови"
        s.add(TrackLink(track_id=t.id, service="spotify", external_id="spK"))
        await s.flush()
        await tags.sync(s)
    return env["client"]


def listen(song: str, ms: int, at: datetime, n: str) -> list[dict]:
    a = dict(nd_song_id=song, playback_id=f"p{n}", device_id="d1")
    return [ev("start", at=at, listened_ms=0, **a), ev("finish" if ms >= 30000 else "skip", at=at + timedelta(milliseconds=ms), listened_ms=ms, **a)]


async def test_tops_of_a_period_and_the_column(c):
    now = datetime.now(UTC)
    await post(c, *listen("ndK", 200_000, now - timedelta(hours=3), "1"), *listen("ndK", 60_000, now - timedelta(hours=2), "2"),
               *listen("ndX", 240_000, now - timedelta(hours=1), "3"), *listen("ndX", 5_000, now - timedelta(minutes=30), "4"),
               *listen("ndK", 100_000, now - timedelta(days=40), "5"),
               *listen("ndX", 900, now - timedelta(minutes=5), "6"))  # leafed through: not even a skip

    r = (await c.get("/api/stats", params={"period": "week"})).json()
    assert r["summary"] == {"ms": 505_000, "plays": 3, "tracks": 2, "streak": 1, "skips": 1, "attempts": 4}
    assert [(x["name"], x["sub"], x["plays"], x["nd_song_id"]) for x in r["tracks"]["items"]] == [
        ("Группа крови", "Кино", 2, "ndK"), ("Своё", "Кто-то", 1, "ndX")]
    assert [(x["name"], x["plays"]) for x in r["artists"]["items"]] == [("Кино", 2), ("Кто-то", 1)]
    assert [(x["name"], x["plays"]) for x in r["genres"]["items"]] == [("Рок", 2)]  # a track without a genre is not there
    assert [(x["name"], x["sub"]) for x in r["albums"]["items"]] == [("Группа крови", "Кино")]
    assert sum(r["hours"]) == sum(r["weekdays"]) == 3

    # by time the order is another, and a skip adds its seconds
    r = (await c.get("/api/stats", params={"period": "week", "by": "time", "limit": 1})).json()
    assert [(x["name"], x["ms"]) for x in r["tracks"]["items"]] == [("Группа крови", 260_000)] and r["tracks"]["total"] == 2
    assert sum(r["hours"]) == 505_000

    assert (await c.get("/api/stats", params={"period": "all"})).json()["summary"]["plays"] == 4
    # the last 8 weeks of a track, and its place in the period before (the listen of 40 days ago is week 2 of 0…7)
    top = r["tracks"]["items"][0]
    assert (top["weeks"], top["was"], top["fresh"]) == ([0, 0, 1, 0, 0, 0, 0, 2], None, True)
    month = (await c.get("/api/stats", params={"period": "month"})).json()["tracks"]["items"]
    assert [(x["name"], x["was"], x["fresh"]) for x in month] == [("Группа крови", 1, False), ("Своё", None, True)]
    one = (await c.get("/api/stats/track", params={"nd_song_id": "ndK"})).json()
    assert (one["plays"], one["ms"], one["weeks"]) == (3, 360_000, [0, 0, 1, 0, 0, 0, 0, 2]) and one["first_at"] < one["last_at"]
    assert (await c.get("/api/stats/track", params={"nd_song_id": "nope"})).json()["plays"] == 0
    assert (await c.get("/api/stats/counts")).json() == {"ndK": 3, "ndX": 1}


async def test_auto_playlists(c):
    now = datetime.now(UTC)
    old = [x for i in range(3) for x in listen("ndX", 100_000, now - timedelta(days=200 + i), f"o{i}")]
    await post(c, *old, *listen("ndK", 100_000, now - timedelta(days=100), "a"),
               *listen("ndK", 100_000, now - timedelta(days=2), "b"), *listen("ndK", 100_000, now - timedelta(days=1), "c"))

    async def auto(kind: str) -> list:
        return [(x["nd_song_id"], x["plays"]) for x in (await c.get(f"/api/stats/auto/{kind}")).json()["items"]]

    assert await auto("top-month") == [("ndK", 2)]
    assert await auto("top-year") == [("ndK", 3), ("ndX", 3)]  # as many: the one listened to later is first
    assert await auto("top-all") == [("ndK", 3), ("ndX", 3)]
    assert await auto("forgotten") == [("ndX", 3)]  # much, and not once in three months
    assert (await c.get("/api/stats/auto/nope")).status_code == 404


def entry(ts: str, ms: int, title: str, artist: str, uri: str | None, album: str = "A") -> dict:
    return {"ts": ts, "ms_played": ms, "master_metadata_track_name": title, "master_metadata_album_artist_name": artist,
            "master_metadata_album_album_name": album, "spotify_track_uri": uri}


async def test_the_history_of_spotify(c):
    year = datetime.now(UTC).year
    rows = [
        entry(f"{year - 1}-03-01T10:00:00Z", 200_000, "Gruppa krovi", "Kino", "spotify:track:spK"),  # by its Spotify id
        entry(f"{year - 1}-03-01T10:00:40Z", 200_000, "Gruppa krovi", "Kino", "spotify:track:spK"),  # the same listen twice
        entry(f"{year - 1}-03-02T10:00:00Z", 100_000, "Своё", "Кто-то", "spotify:track:other"),  # no link: not the library's
        entry(f"{year - 1}-03-03T10:00:00Z", 9_000, "Elsewhere", "Nobody", "spotify:track:zz"),  # a skip
        {"ts": f"{year - 1}-03-04T10:00:00Z", "ms_played": 50_000, "master_metadata_track_name": None,
         "episode_name": "A podcast", "spotify_episode_uri": "spotify:episode:1"},
    ]
    short = [{"endTime": f"{year - 1}-03-05 11:00", "artistName": "Кто-то", "trackName": "Своё", "msPlayed": 90_000}]
    archive = io.BytesIO()
    with zipfile.ZipFile(archive, "w") as z:
        z.writestr("Spotify Extended Streaming History/Streaming_History_Audio_2024_0.json", json.dumps(rows))
        z.writestr("Spotify Extended Streaming History/Streaming_History_Video_2024.json", json.dumps(rows))
        z.writestr("Spotify Extended Streaming History/ReadMeFirst.pdf", b"%PDF")
    files = [("files", ("my_spotify_data.zip", archive.getvalue(), "application/zip")),
             ("files", ("StreamingHistory_music_0.json", json.dumps(short).encode(), "application/json"))]

    r = await c.post("/api/stats/import", files=files)
    assert r.status_code == 200, r.text
    assert r.json() == {"found": 5, "added": 4, "duplicates": 1, "linked": 2, "outside": 2, "listens": 3}
    # again: nothing new
    assert (await c.post("/api/stats/import", files=files)).json()["added"] == 0

    r = (await c.get("/api/stats", params={"period": "all"})).json()
    assert r["imported"] == 4
    assert {(x["name"], x["plays"], x["nd_song_id"]) for x in r["tracks"]["items"]} == {
        ("Группа крови", 1, "ndK"),  # shown as the library has it
        ("Своё", 1, "ndX"),  # the short export has no ids: by artist and title
        ("Своё", 1, None)}  # an id the library has no link for: only counted
    assert (await c.get("/api/stats", params={"period": "month"})).json()["summary"]["attempts"] == 0
    assert (await c.get("/api/stats/counts")).json() == {"ndK": 1, "ndX": 1}

    assert (await c.post("/api/stats/import", files=[("files", ("x.json", b"{\"a\": 1}", "application/json"))])).status_code == 400
    assert (await c.delete("/api/stats/import")).json()["removed"] == 4
    assert (await c.get("/api/stats/counts")).json() == {}


async def test_a_navidrome_scrobble_is_a_listen(c):
    from app.db import session_scope
    from app.models.accounts import User
    from app.models.base import utcnow
    from app.models.plays import PlayEvent

    async with session_scope() as s:
        user = (await s.execute(select(User))).scalars().first()
        s.add(PlayEvent(user_id=user.id, event_id="nd:1", ts=utcnow() - timedelta(hours=1), kind="finish", nd_song_id="ndK",
                        client="navidrome", duration_s=245))
    r = (await c.get("/api/stats", params={"period": "week"})).json()
    assert (r["summary"]["plays"], r["summary"]["ms"]) == (1, 245_000)
    assert await add_track("Новый", "Трек", "ndN") and (await c.get("/api/stats/counts")).json() == {"ndK": 1}


async def test_a_catalog_track_listened_to_becomes_a_track_and_counts_as_one(c):
    """30 seconds of a catalog track the Hub had not met: it is a track from then on — in the statistics, and one
    to tag. A track only leafed through is not."""
    from sqlalchemy import select

    from app.db import session_scope
    from app.models.library import Track

    at = datetime.now(UTC).replace(microsecond=0) - timedelta(hours=1)
    meta = {"title": "Новая песня", "artist_credit": "Ноунейм", "album": "Альбом", "duration_s": 200}
    a = dict(ref="hm:777", playback_id="pa", device_id="d1", track_metadata=meta)
    b = dict(ref="hm:888", playback_id="pb", device_id="d1", track_metadata={**meta, "title": "Пролистал"})
    await post(c, ev("start", at=at, listened_ms=0, **a), ev("finish", at=at + timedelta(seconds=200), listened_ms=200000, **a),
               ev("start", at=at + timedelta(minutes=5), listened_ms=0, **b),
               ev("skip", at=at + timedelta(minutes=5, seconds=5), listened_ms=5000, **b))
    async with session_scope() as s:
        tracks = {t.ref: t for t in (await s.execute(select(Track).where(Track.ref.in_(["hm:777", "hm:888"])))).scalars()}
    assert set(tracks) == {"hm:777"} and (tracks["hm:777"].title, tracks["hm:777"].artist) == ("Новая песня", "Ноунейм")
    assert tracks["hm:777"].path is None  # known, with no file

    top = (await c.get("/api/stats", params={"period": "week", "limit": 5})).json()["tracks"]["items"]
    assert [(x["name"], x["plays"]) for x in top if x["name"] == "Новая песня"] == [("Новая песня", 1)]
    tag = (await c.post("/api/tags", json={"name": "Услышал"})).json()["id"]
    r = await c.post("/api/tags/assign", json={"track_ids": [tracks["hm:777"].id], "add": [tag], "remove": []})
    assert tag in r.json()["map"][str(tracks["hm:777"].id)]


async def test_lists_of_a_rule_are_playlists_of_navidrome(c, monkeypatch):
    """«Для вас»: the tops and «Давно не слушал» are written to Navidrome as playlists — made once there are songs,
    rewritten only when the songs change."""
    from app import for_you
    from app.db import session_scope
    from app.models.accounts import User
    from app.models.mixes import ForYouList

    now = datetime.now(UTC)
    await post(c, *listen("ndK", 100_000, now - timedelta(days=2), "a"), *listen("ndK", 100_000, now - timedelta(days=1), "b"))
    put: list[tuple] = []

    async def fake_put(user, playlist_id, kind, songs):
        put.append((playlist_id, kind, list(songs)))
        return playlist_id or f"pl-{kind}"

    monkeypatch.setattr(for_you, "put", fake_put)
    async with session_scope() as s:
        user_id = (await s.execute(select(User.id))).scalars().first()
    assert await for_you.refresh(user_id) == 3
    assert put == [(None, "top-month", ["ndK"]), (None, "top-year", ["ndK"]), (None, "top-all", ["ndK"])]  # «Давно не слушал» is empty: no playlist
    async with session_scope() as s:
        rows = {r.kind: (r.nd_playlist_id, r.songs_json) for r in (await s.execute(select(ForYouList))).scalars()}
        assert rows["top-month"] == ("pl-top-month", ["ndK"]) and rows["forgotten"] == (None, [])
        assert await for_you.playlist_ids(s) == {"pl-top-month", "pl-top-year", "pl-top-all"}
    assert await for_you.refresh(user_id) == 0 and len(put) == 3  # nothing changed: nothing is written

    await post(c, *listen("ndX", 100_000, now - timedelta(hours=1), "x"))
    assert await for_you.refresh(user_id) == 3
    assert put[3] == ("pl-top-month", "top-month", ["ndK", "ndX"])  # the same playlist, its songs replaced


async def test_an_issue_of_discoveries_is_a_mix_of_the_week(c, monkeypatch):
    """«Открытия недели»: the issue's tracks are downloaded quietly and written to a playlist of their own; a new
    issue closes the previous one and leaves the daily mix alone."""
    from types import SimpleNamespace

    from app import for_you
    from app.catalog.models import CatalogTrack
    from app.db import session_scope
    from app.library.owned import quiet
    from app.mixes import core
    from app.models.accounts import User
    from app.models.downloads import DownloadItem
    from app.models.library import Track
    from app.models.mixes import Mix

    put: list[tuple] = []

    async def fake_put(user, playlist_id, kind, songs):
        put.append((kind, list(songs)))
        return "pl-weekly"

    monkeypatch.setattr(for_you, "put", fake_put)

    def cand(i: int, song: str | None = None, track_id: int | None = None):
        t = CatalogTrack(ref=f"dz:{900 + i}", source="dz", id=str(900 + i), title=f"Новое {i}", artist="Некто", duration_s=200)
        return SimpleNamespace(track=t, nd_song_id=song, library_track_id=track_id, generator="ytm_radio", score=0.5,
                               features=lambda t=t: {"track": t.model_dump(mode="json")})

    async with session_scope() as s:
        user_id = (await s.execute(select(User.id))).scalars().first()
        owned = (await s.execute(select(Track.id).where(Track.nd_song_id == "ndK"))).scalar_one()
        daily = Mix(user_id=user_id, title="Микс", mode="normal", status="active")
        s.add(daily)
        await s.flush()
        daily_id = daily.id

    first = await core.save_weekly(user_id, [cand(1), cand(2, "ndK", owned)], issue_id=1, description="Неделя")
    assert put == [("weekly", ["ndK"])]  # what the library has is in the playlist at once
    async with session_scope() as s:
        mix = await s.get(Mix, first)
        assert (mix.kind, mix.nd_playlist_id, mix.status) == ("weekly", "pl-weekly", "active")
        dls = list((await s.execute(select(DownloadItem))).scalars())
        assert [d.query_json["meta"]["track_ref"] for d in dls] == ["dz:901"] and quiet(dls[0].query_json)
        assert (await core.current_mix(s, user_id)).id == daily_id  # «Микс дня» is still the daily one

    second = await core.save_weekly(user_id, [cand(3)], issue_id=2, description="Неделя")
    async with session_scope() as s:
        assert (await s.get(Mix, first)).status == "closed" and (await s.get(Mix, second)).status == "active"
        assert (await s.get(Mix, daily_id)).status == "active"  # a new issue closes issues, not the daily mix
        left = {d.query_json["meta"]["track_ref"]: d.status for d in (await s.execute(select(DownloadItem))).scalars()}
        assert left["dz:901"] == "cancelled" and left["dz:903"] == "queued"  # the old issue's download not started is dropped


async def test_the_lists_for_you_are_told_alike(c):
    """`/api/for-you`: every list the Hub makes by itself, with its count; one of them as its page shows it."""
    now = datetime.now(UTC)
    await post(c, *listen("ndK", 100_000, now - timedelta(days=2), "a"), *listen("ndK", 100_000, now - timedelta(days=1), "b"))
    lists = (await c.get("/api/for-you")).json()
    assert [(x["kind"], x["title"], x["count"]) for x in lists] == [
        ("mix", "Микс дня", None), ("weekly", "Открытия недели", None), ("top-month", "Топ месяца", 1),
        ("top-year", "Топ года", 1), ("top-all", "Топ за всё время", 1), ("forgotten", "Давно не слушал", 0)]

    top = (await c.get("/api/for-you/top-month")).json()
    assert (top["title"], top["context"], top["plays"], top["plays_label"]) == ("Топ месяца", "auto", {"ndK": 2}, "За месяц")
    assert [(t["nd_song_id"], t["owned"], t["added_at"]) for t in top["tracks"]] == [("ndK", True, None)]
    assert top["mix"] is None and top["weekly"] is None and top["refresh_s"] is None

    mix = (await c.get("/api/for-you/mix")).json()  # none was built: the page still gets the settings
    assert mix["tracks"] == [] and mix["mix"]["id"] is None and mix["mix"]["settings"]["mode"] == "normal"
    weekly = (await c.get("/api/for-you/weekly")).json()
    assert weekly["tracks"] == [] and weekly["weekly"]["issues"] == [] and weekly["context"] == "discoveries"
    assert (await c.get("/api/for-you/nope")).status_code == 404
    assert (await c.get("/api/for-you/weekly", params={"issue": 99})).status_code == 404


async def test_the_history_is_the_listens_one_after_another(c):
    """«История»: the newest first, each with where it was played from; a listen of a few seconds is not shown; one
    can be taken out, and leaves the statistics too."""
    from app.db import session_scope
    from app.models.accounts import User
    from app.models.playlists import Playlist

    async with session_scope() as s:
        user_id = (await s.execute(select(User.id))).scalars().first()
        pl = Playlist(user_id=user_id, kind="user", name="JAPAN")
        s.add(pl)
        await s.flush()
        page = f"/playlist/{pl.id}"
    now = datetime.now(UTC)
    old = listen("ndK", 100_000, now - timedelta(days=2, hours=1), "a")  # another day in any time zone, at any hour
    for e in old:
        e["context"], e["page"] = "playlist", page
    skipped = listen("ndX", 12_000, now - timedelta(hours=2), "b")
    for e in skipped:
        e["context"] = "liked"
    await post(c, *old, *skipped, *listen("ndK", 3_000, now - timedelta(hours=1), "c"))  # the last: leafing through

    got = (await c.get("/api/plays/history")).json()
    assert got["total"] == 2 and got["next_offset"] is None
    first, second = got["items"]
    assert (first["title"], first["finished"], first["ms"], first["from"], first["from_to"]) == ("Своё", False, 12_000, "Любимое", "/liked")
    assert (second["title"], second["finished"], second["from"], second["from_to"]) == ("Группа крови", True, "JAPAN", page)
    assert second["track"]["nd_song_id"] == "ndK" and first["day"] != second["day"]
    assert got["days"][second["day"]] == {"count": 1, "ms": 100_000}

    assert [x["title"] for x in (await c.get("/api/plays/history", params={"show": "finished"})).json()["items"]] == ["Группа крови"]
    assert [x["title"] for x in (await c.get("/api/plays/history", params={"show": "skipped"})).json()["items"]] == ["Своё"]
    assert [x["title"] for x in (await c.get("/api/plays/history", params={"q": "крови"})).json()["items"]] == ["Группа крови"]
    assert (await c.get("/api/plays/history", params={"limit": 1})).json()["next_offset"] == 1

    assert (await c.get("/api/stats", params={"period": "all"})).json()["summary"]["plays"] == 1
    assert (await c.delete("/api/plays/history", params={"uid": second["uid"]})).status_code == 200
    assert (await c.delete("/api/plays/history", params={"uid": second["uid"]})).status_code == 404
    assert [x["title"] for x in (await c.get("/api/plays/history")).json()["items"]] == ["Своё"]
    assert (await c.get("/api/stats", params={"period": "all"})).json()["summary"]["plays"] == 0  # gone from the count too


async def test_counts_matches_listened_across_hub_scrobbles_and_spotify_history(c):
    from app import stats
    from app.db import session_scope
    from app.models.accounts import User
    from app.models.plays import PlayEvent

    now = datetime.now(UTC)
    await post(
        c,
        *listen("ndK", 120_000, now - timedelta(hours=3), "c1"),
        *listen("ndX", 15_000, now - timedelta(hours=2), "c2"),  # short skip, not counted for normal track
    )
    # Short track (< 60s): 20s listen counts because duration_s == 30 -> threshold == 15_000ms
    await add_track("Блиц", "Короткий", "ndShort", duration_s=30)
    async with session_scope() as s:
        user_id = (await s.execute(select(User.id))).scalars().first()
        # Navidrome scrobble without playback_id/device_id
        s.add(PlayEvent(
            user_id=user_id, event_id="scrobble-1", ts=now.replace(tzinfo=None) - timedelta(hours=1),
            kind="finish", nd_song_id="ndK", client="navidrome",
        ))
    short_events = listen("ndShort", 20_000, now - timedelta(minutes=30), "c3")
    for e in short_events:
        e["duration_s"] = 30
    await post(c, *short_events)

    # Import Spotify history matching ndK via spotify_id ("spK") and ndX via fingerprint
    history_rows = [
        {"ts": (now - timedelta(days=5)).isoformat(), "ms_played": 90_000,
         "master_metadata_track_name": "Группа крови", "master_metadata_album_artist_name": "Кино",
         "spotify_track_uri": "spotify:track:spK"},
        {"ts": (now - timedelta(days=4)).isoformat(), "ms_played": 45_000,
         "master_metadata_track_name": "Своё", "master_metadata_album_artist_name": "Кто-то"},
        {"ts": (now - timedelta(days=3)).isoformat(), "ms_played": 5_000,
         "master_metadata_track_name": "Своё", "master_metadata_album_artist_name": "Кто-то"},
    ]
    r = await c.post("/api/stats/import", files={"files": ("StreamingHistory0.json", json.dumps(history_rows).encode(), "application/json")})
    assert r.status_code == 200, r.text

    got = (await c.get("/api/stats/counts")).json()
    assert got == {"ndK": 3, "ndX": 1, "ndShort": 1}

    # Verify exact parity with `listened()`
    async with session_scope() as s:
        user_id = (await s.execute(select(User.id))).scalars().first()
        lib, everything = await stats.listened(s, user_id)
        expected: dict[str, int] = {}
        for p in everything:
            if p.counted and p.track_id is not None and (nd := lib.tracks[p.track_id].nd_song_id):
                expected[nd] = expected.get(nd, 0) + 1
    assert got == expected

    # Forgetting Spotify history invalidates the grouped history cache
    assert (await c.delete("/api/stats/import")).status_code == 200
    assert (await c.get("/api/stats/counts")).json() == {"ndK": 2, "ndShort": 1}


async def test_sql_stats_overview_auto_track_and_plays_since_parity(c):
    """SQL-backed `overview`, `auto`, `track`, and incremental `plays(since=...)` match full `listened()` semantics."""
    from app import stats
    from app.db import session_scope
    from app.models.accounts import User

    now = datetime.now(UTC).replace(microsecond=0)
    await post(
        c,
        *listen("ndK", 180_000, now - timedelta(days=2, hours=2), "p1"),
        *listen("ndK", 90_000, now - timedelta(hours=3), "p2"),
        *listen("ndX", 10_000, now - timedelta(hours=2), "p3"),  # skip (10s)
        *listen("ndX", 150_000, now - timedelta(days=120), "p4"),
        *listen("ndX", 150_000, now - timedelta(days=119), "p5"),
        *listen("ndX", 150_000, now - timedelta(days=118), "p6"),
    )
    history_rows = [
        {"ts": (now - timedelta(days=10)).isoformat(), "ms_played": 200_000,
         "master_metadata_track_name": "Группа крови", "master_metadata_album_artist_name": "Кино",
         "master_metadata_album_album_name": "Группа крови", "spotify_track_uri": "spotify:track:spK"},
        {"ts": (now - timedelta(days=40)).isoformat(), "ms_played": 60_000,
         "master_metadata_track_name": "Вне библиотеки", "master_metadata_album_artist_name": "Гость",
         "master_metadata_album_album_name": "Сингл", "spotify_track_uri": "spotify:track:spUnlinked"},
    ]
    r = await c.post("/api/stats/import", files={"files": ("StreamingHistory0.json", json.dumps(history_rows).encode(), "application/json")})
    assert r.status_code == 200

    async with session_scope() as s:
        uid = (await s.execute(select(User.id))).scalars().first()
        assert uid is not None
        # Non-UTC timezone + both metrics across periods
        ov_month = await stats.overview(s, uid, period="month", by="plays", timezone="Europe/Moscow", limit=10)
        assert ov_month.summary.plays == 3 and ov_month.summary.skips == 1 and ov_month.summary.attempts == 4
        assert ov_month.imported == 2
        ov_all_time = await stats.overview(s, uid, period="all", by="time", timezone="Europe/Moscow", limit=10)
        assert ov_all_time.summary.plays == 7 and ov_all_time.summary.attempts == 8

        # `auto` forgotten vs top-month
        forgotten = await stats.auto(s, uid, "forgotten")
        assert [(x.nd_song_id, x.plays) for x in forgotten] == [("ndX", 3)]
        top_month = await stats.auto(s, uid, "top-month")
        assert [(x.nd_song_id, x.plays) for x in top_month] == [("ndK", 3)]

        # `track` single-song SQL matches `listened`
        trk = await stats.track(s, uid, "ndK")
        assert trk.plays == 3 and trk.ms == 470_000 and sum(trk.weeks) == 3

        # Incremental `plays(since=...)` returns strictly newer plays
        cutoff = (now - timedelta(hours=5)).replace(tzinfo=None)
        inc = await stats.plays(s, uid, since=cutoff)
        assert len(inc) == 2 and all(p.ts > cutoff for p in inc)

        # `stats.track` falls back to `ref` when `nd_song_id` on an old PlayEvent is stale/deleted
        from app.models.library import Track, TrackFile
        from app.models.plays import PlayEvent

        tr = Track(artist="StaleA", title="StaleT", fingerprint="stale-fp", ref="dz:stale-ref", duration_s=200)
        s.add(tr)
        await s.flush()
        s.add(TrackFile(track_id=tr.id, uid="stale-tf", path="stale/1.mp3", nd_song_id="nd-current-stale", main=True))
        naive_now = now.replace(tzinfo=None)
        s.add_all([
            PlayEvent(
                user_id=uid, event_id="ev-stale-pb", ts=naive_now - timedelta(minutes=30),
                kind="finish", client="pwa", ref="dz:stale-ref", nd_song_id="nd-deleted-old",
                playback_id="pb-stale", device_id="dev-stale", listened_ms=180_000, duration_s=200,
                received_at=naive_now,
            ),
            PlayEvent(
                user_id=uid, event_id="ev-stale-sc", ts=naive_now - timedelta(minutes=20),
                kind="finish", client="navidrome", ref="dz:stale-ref", nd_song_id="nd-deleted-old",
                duration_s=200, received_at=naive_now,
            ),
        ])
        await s.flush()
        stale_out = await stats.track(s, uid, "nd-current-stale", now=naive_now)
        assert stale_out.plays == 2 and stale_out.ms == 380_000


def test_history_track_falls_back_to_sp_ref_and_fingerprint() -> None:
    from app import stats
    from app.matching.normalize import fingerprint

    lib = stats.Library(
        tracks={},
        by_song={},
        by_ref={"sp:abc123": 10},
        by_spotify={},
        by_fingerprint={fingerprint("Кино", "Война"): 20},
    )
    assert stats._history_track(lib, "abc123", "sp:abc123") == 10
    assert stats._history_track(lib, None, "sp:abc123") == 10
    assert stats._history_track(lib, "missing", "sp:missing", artist="Кино", title="Война") == 20
    assert stats._history_track(lib, "missing", "sp:missing") is None
