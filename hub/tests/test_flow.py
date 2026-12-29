"""End-to-end flow through the HTTP API with a fake provider, fake Deezer and a mocked Navidrome.

Needs ffmpeg/ffprobe (generates real audio and runs the post-download check) — runs in Docker, skipped on Windows.
"""

from __future__ import annotations

import asyncio
import io
import json
import os
import shutil
import subprocess
from datetime import date
from pathlib import Path

import httpx
import pytest

from tests.support import FakeDeezer, FakeProvider, app_client, filed_track, offline_respx

FFMPEG = os.environ.get("FFMPEG_BIN", "ffmpeg")
pytestmark = pytest.mark.skipif(shutil.which(FFMPEG) is None, reason="ffmpeg not installed")


def make_mp3(path: Path, seconds: int = 4) -> Path:
    subprocess.run(
        [FFMPEG, "-v", "error", "-y", "-f", "lavfi", "-i", f"sine=frequency=440:duration={seconds}",
         "-b:a", "128k", str(path)],
        check=True,
    )
    return path


def jpeg_bytes() -> bytes:
    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB", (64, 64), (200, 30, 30)).save(buf, "JPEG")
    return buf.getvalue()


def found(q):
    """What the fake hitmoz finds for any query: the song and its karaoke version."""
    from app.providers.base import Candidate

    return [
        Candidate(provider="hitmoz", provider_id="1", artist=q.artist, title=q.title, duration_s=4,
                  bitrate_kbps=320, page_url="https://hm.test/song/1", download_url="https://hm.test/get/1",
                  upload_date=date(2019, 5, 1)),
        Candidate(provider="hitmoz", provider_id="2", artist=q.artist, title=q.title + " (караоке)",
                  duration_s=4, page_url="https://hm.test/song/2"),
    ]


def reupload_found(q):
    """What the fake YouTube re-uploads find: a small channel's copy titled "(без цензуры)"."""
    from app.providers.base import Candidate

    return [Candidate(provider="yt_reupload", provider_id="r1", artist=q.artist, title=q.title, duration_s=4,
                      explicit=True, upload_date=date(2026, 6, 1), page_url="https://yt.test/watch?v=r1",
                      extra={"reupload": True, "uncensored": True})]


@pytest.fixture(scope="session")
def src_mp3(tmp_path_factory) -> Path:
    """The file every fake download gets (read-only: the provider copies it)."""
    return make_mp3(tmp_path_factory.mktemp("src") / "src.mp3")


@pytest.fixture
async def env(hub_env, src_mp3):
    from app import config
    from app.main import create_app
    from app.services import svc

    music = hub_env
    app = create_app()
    src = src_mp3
    state = {"songs": [], "playlists": {}, "scans": 0, "stars": [], "ids": {}}

    def nd_handler(request: httpx.Request) -> httpx.Response:
        ep = request.url.path.rsplit("/", 1)[-1]
        params = httpx.QueryParams(request.content.decode()) if request.method == "POST" else request.url.params
        ok = {"status": "ok", "version": "1.16.1"}
        if ep == "ping":
            return httpx.Response(200, json={"subsonic-response": ok})
        if ep == "getUser":
            return httpx.Response(200, json={"subsonic-response": {**ok, "user": {"adminRole": params["u"] == "admin"}}})
        if ep == "startScan":
            state["scans"] += 1
            # the scan "discovers" every file in the library folder; a song keeps its id across scans
            lib = music / "library"
            ids = state["ids"]
            for p in sorted(lib.rglob("*.mp3")):
                ids.setdefault(p.relative_to(lib).as_posix(), f"nd{len(ids)}")
            state["songs"] = [
                {"id": ids[p.relative_to(lib).as_posix()], "title": p.stem.split(" - ", 1)[-1],
                 "path": p.relative_to(lib).as_posix(), "album": p.parent.name.split(" - ", 1)[-1], "duration": 4}
                for p in sorted(lib.rglob("*.mp3"))
            ]
            return httpx.Response(200, json={"subsonic-response": {**ok, "scanStatus": {"scanning": False}}})
        if ep == "getScanStatus":
            return httpx.Response(200, json={"subsonic-response": {**ok, "scanStatus": {"scanning": False}}})
        if ep == "search3":
            return httpx.Response(200, json={"subsonic-response": {**ok, "searchResult3": {"song": state["songs"]}}})
        if ep == "createPlaylist":
            pid = params.get("playlistId") or f"pl{len(state['playlists']) + 1}"
            name = params.get("name") or state["playlists"].get(pid, {}).get("name")
            state["playlists"][pid] = {"name": name, "songs": params.get_list("songId")}
            return httpx.Response(200, json={"subsonic-response": {**ok, "playlist": {"id": pid, "name": params.get("name")}}})
        if ep == "getPlaylist":
            pl = state["playlists"][params["id"]]
            return httpx.Response(200, json={"subsonic-response": {**ok, "playlist": {
                "id": params["id"], "name": pl["name"], "entry": [{"id": i} for i in pl["songs"]]}}})
        if ep == "star":
            state["stars"] += [i for i in params.get_list("id") if i not in state["stars"]]
            return httpx.Response(200, json={"subsonic-response": ok})
        if ep == "unstar":
            state["stars"][:] = [i for i in state["stars"] if i not in params.get_list("id")]
            return httpx.Response(200, json={"subsonic-response": ok})
        if ep == "getStarred2":
            songs = [{"id": i} for i in dict.fromkeys(state["stars"])]
            return httpx.Response(200, json={"subsonic-response": {**ok, "starred2": {"song": songs}}})
        if ep == "updatePlaylist":
            state["playlists"][params["playlistId"]]["songs"] += params.get_list("songIdToAdd")
            return httpx.Response(200, json={"subsonic-response": ok})
        return httpx.Response(200, json={"subsonic-response": {**ok}})

    async with app.router.lifespan_context(app):
        # the fake provider enriches every file as explicit, as before
        fake = FakeProvider("hitmoz", found, src=src, explicit={"1": True, "2": True})
        svc.providers = {"hitmoz": fake}
        svc.deezer = FakeDeezer(duration_s=4, preview=None, cover_url="https://img.test/cover.jpg")
        config.get_settings().cfg.sources.ru = ["hitmoz"]
        config.get_settings().cfg.sources.default = ["hitmoz"]
        with offline_respx() as mock:
            mock.route(host="navidrome.test").mock(side_effect=nd_handler)
            mock.get("https://img.test/cover.jpg").mock(
                return_value=httpx.Response(200, content=jpeg_bytes(), headers={"content-type": "image/jpeg"}))
            async with app_client(app) as client:
                yield {"app": app, "client": client, "state": state, "music": music, "fake": fake, "src": src, "mock": mock}


async def drain_jobs(max_rounds: int = 20) -> None:
    from sqlalchemy import select

    from app.db import session_scope
    from app.jobs.queue import _claim, run_job
    from app.models.base import utcnow
    from app.models.system import Job

    for _ in range(max_rounds):
        async with session_scope() as s:
            # ignore delays in tests
            for j in (await s.execute(select(Job).where(Job.status == "queued"))).scalars():
                j.run_after = utcnow()
        job = await _claim("test")
        if job is None:
            return
        await run_job(job)


async def run_one_job() -> None:
    from app.jobs.queue import _claim, run_job

    job = await _claim("test")
    assert job is not None
    await run_job(job)


async def test_download_import_scan_playlist_dedupe(env):
    c = env["client"]
    r = await c.post("/api/downloads", json={
        "items": [{"artist": "Кино", "title": "Группа крови"}],
        "new_playlist_name": "Тест",
    })
    assert r.status_code == 200, r.text
    playlist_id = r.json()["playlist_id"]  # the Hub's playlist; Navidrome gets a mirror of it (pl1)
    assert playlist_id
    await drain_jobs()

    items = (await c.get("/api/downloads")).json()
    assert items[0]["status"] == "done", items
    assert items[0]["provider"] == "hitmoz"
    assert items[0]["nd_song_id"] == "nd0" and items[0]["playlist_id"] == playlist_id
    assert env["fake"].fetched == 1
    # the journal of the download: what was asked, where it was looked for, the file taken (only in the detail view)
    assert items[0].get("log") is None
    log = (await c.get(f"/api/downloads/{items[0]['id']}")).json()["log"]
    texts = [x["text"] for x in log]
    assert texts[0] == "Запрос: Кино — Группа крови" and any(x.startswith("Поиск в hitmoz: ") for x in texts)
    took = next(x for x in log if x["text"].startswith("Выбран: совпадение "))
    assert took["kind"] == "ok" and took["cand"]["provider"] == "hitmoz" and took["cand"]["page_url"]
    assert texts[-1] == "Теги и обложка записаны, файл в библиотеке" and all(x["t"] for x in log)

    files = list((env["music"] / "library").rglob("*.mp3"))
    assert len(files) == 1
    rel = files[0].relative_to(env["music"] / "library").as_posix()
    assert rel == "Кино/1988 - Группа крови/1-01 - Группа крови.mp3"
    assert (files[0].parent / "cover.jpg").is_file()
    assert env["state"]["playlists"]["pl1"]["songs"] == ["nd0"]

    from app.library.tagger import read_tags

    tags = read_tags(files[0])
    assert tags["title"] == "Группа крови" and tags["album"] == "Группа крови" and tags["homemusic_track_id"]
    assert tags["isrc"] == "RUA1D8800001"

    r = await c.get("/api/library/track-source", params={"nd_song_id": "nd0"})
    assert r.status_code == 200 and r.json()["source"] == "hitmoz", r.text
    assert (await c.get("/api/library/track-source", params={"nd_song_id": "nope"})).status_code == 404

    # second request: already owned → no new download, linked at once
    r = await c.post("/api/downloads", json={"items": [{"artist": "КИНО", "title": "группа крови"}],
                                             "new_playlist_name": "Already owned"})
    assert r.json()["already_owned"] == 1
    await drain_jobs()
    assert env["fake"].fetched == 1
    assert len(list((env["music"] / "library").rglob("*.mp3"))) == 1
    assert env["state"]["playlists"]["pl2"]["songs"] == ["nd0"]

    # catalog album page shows ownership
    r = await c.get("/api/catalog/album/dz:10")
    assert r.json()["owned_status"] == "full"


async def test_review_does_not_block_playlist_and_a_file_picked_later_joins_it(env):
    c, state = env["client"], env["state"]
    r = await c.post("/api/downloads", json={
        "items": [{"artist": "Неизвестный", "title": "Демо"},
                  {"artist": "Кино", "title": "Группа крови"}],
        "new_playlist_name": "Review",
    })
    assert r.status_code == 200, r.text
    await drain_jobs()
    items = (await c.get("/api/downloads")).json()
    review = next(i for i in items if i["status"] == "needs_review")
    assert state["playlists"]["pl1"]["songs"] == ["nd0"]
    last = (await c.get(f"/api/downloads/{review['id']}")).json()["log"][-1]
    assert last["kind"] == "bad" and last["text"].startswith("Итог: ") and last["text"].endswith("Нужен ваш выбор")
    # the finished one leaves the list at once; its row stays, so the order below still holds
    r = await c.post("/api/downloads/clear")
    assert r.status_code == 200 and r.json()["removed"] == 1, r.text
    assert [i["status"] for i in (await c.get("/api/downloads")).json()] == ["needs_review"]

    # Asked for by its names only, the song is a track once a file is picked: it joins the playlist then.
    r = await c.post(f"/api/downloads/items/{review['id']}/retry", json={"candidate_index": 0})
    assert r.status_code == 200, r.text
    await drain_jobs()
    assert state["playlists"]["pl1"]["songs"] == ["nd0", "nd1"]
    r = await c.post("/api/downloads/clear")
    assert r.status_code == 200 and r.json()["removed"] == 1, r.text
    assert (await c.get("/api/downloads")).json() == []


async def test_downloads_are_retried_and_removed_several_at_once(env):
    c, state = env["client"], env["state"]
    r = await c.post("/api/downloads", json={
        "items": [{"artist": "Неизвестный", "title": "Демо"}, {"artist": "Кино", "title": "Группа крови"}],
        "new_playlist_name": "Review"})
    assert r.status_code == 200, r.text
    await drain_jobs()
    items = (await c.get("/api/downloads")).json()
    review = next(i for i in items if i["status"] == "needs_review")
    done = next(i for i in items if i["status"] == "done")

    # «Повторить» of several: only the ones that can be looked for again
    r = (await c.post("/api/downloads/retry", json={"ids": [review["id"], done["id"], 999999]})).json()
    assert r == {"queued": 1}
    assert (await c.get(f"/api/downloads/{review['id']}")).json()["status"] == "queued"
    await drain_jobs()
    assert (await c.get(f"/api/downloads/{review['id']}")).json()["status"] == "needs_review"

    # «Убрать»: the unfinished one is cancelled and gone from the list, the playlist goes on without it;
    # the finished one is gone from the list only
    assert (await c.post("/api/downloads/remove", json={"ids": [review["id"], done["id"]]})).json() == {"removed": 2}
    assert (await c.get("/api/downloads")).json() == []
    one = (await c.get(f"/api/downloads/{review['id']}")).json()
    assert (one["status"], one["hidden"]) == ("cancelled", True)
    assert state["playlists"]["pl1"]["songs"] == ["nd0"]
    assert (await c.post("/api/downloads/remove", json={"ids": [review["id"]]})).json() == {"removed": 0}


def add_reuploads(env, *, has_track: bool = True) -> FakeProvider:
    """YouTube re-uploads as a source: the copy titled "(без цензуры)", or nothing."""
    from app.services import svc

    reups = FakeProvider("yt_reupload", reupload_found if has_track else (), src=env["src"])
    svc.providers["yt_reupload"] = reups
    return reups


def explicit_catalog_with_reuploads(env, *, hitmoz_uploaded: date, reuploaded: bool = True) -> FakeProvider:
    """The catalog track is explicit; hitmoz has a copy uploaded on `hitmoz_uploaded`; re-uploads are a source
    (`reuploaded` — they have the track)."""
    from app.services import svc

    dz = svc.deezer
    dz.track = dz.track.model_copy(update={"explicit": True})
    dz.album = dz.album.model_copy(update={"tracks": [dz.track]})
    env["fake"].cands = lambda q: [c.model_copy(update={"upload_date": hitmoz_uploaded}) for c in found(q)]
    return add_reuploads(env, has_track=reuploaded)


async def download_one(c, item: dict) -> dict:
    r = await c.post("/api/downloads", json={"items": [item]})
    assert r.status_code == 200, r.text
    await drain_jobs()
    item = (await c.get("/api/downloads")).json()[0]
    return (await c.get(f"/api/downloads/{item['id']}")).json()


async def test_explicit_russian_track_takes_an_uncensored_reupload_over_a_new_copy(env):
    reups = explicit_catalog_with_reuploads(env, hitmoz_uploaded=date(2026, 5, 1))
    item = await download_one(env["client"], {"artist": "Кино", "title": "Группа крови"})
    assert item["status"] == "done", item
    assert item["provider"] == "yt_reupload" and reups.fetched == 1 and env["fake"].fetched == 0
    assert [x["provider"] for x in item["candidates"]] == ["hitmoz", "yt_reupload"]
    assert item["warnings"] == []


async def test_explicit_track_keeps_matching_copy_over_a_reupload_of_another_song(env):
    reups = explicit_catalog_with_reuploads(env, hitmoz_uploaded=date(2026, 5, 1))
    reups.cands = lambda q: [c.model_copy(update={"title": "Звезда по имени Солнце (Music Video)"})
                            for c in reupload_found(q)]
    item = await download_one(env["client"], {"artist": "Кино", "title": "Группа крови"})
    assert item["status"] == "done"
    assert item["provider"] == "hitmoz"
    assert reups.fetched == 0


async def test_automatic_download_collects_a_different_song_for_manual_review(env):
    env["fake"].cands = lambda q: [found(q)[0].model_copy(update={"title": "Группа крови 2"})]
    item = await download_one(env["client"], {"artist": "Кино", "title": "Группа крови"})
    assert item["status"] == "needs_review"
    assert item["candidates"][0]["title"] == "Группа крови 2"
    assert env["fake"].fetched == 0


async def test_resume_rechecks_automatic_choice_and_verifies_the_downloaded_file(env, monkeypatch):
    from app.db import session_scope
    from app.library import probe
    from app.models.downloads import DownloadItem
    from app.providers.base import TrackQuery

    c, fake = env["client"], env["fake"]
    response = await c.post("/api/downloads", json={"items": [{"artist": "Кино", "title": "Группа крови"}]})
    assert response.status_code == 200, response.text
    item, = (await c.get("/api/downloads")).json()
    wrong = found(TrackQuery(artist="Кино", title="Другая песня"))[0]
    async with session_scope() as s:
        saved = await s.get(DownloadItem, item["id"])
        saved.chosen_candidate_json = wrong.model_dump(mode="json")

    async def tagged(*args, **kwargs):
        return probe.PostcheckResult(ok=True, info=probe.ProbeInfo(duration_s=4, tags={"title": "Чужой трек"}))

    monkeypatch.setattr(probe, "postcheck", tagged)
    await drain_jobs()
    result = (await c.get(f"/api/downloads/{item['id']}")).json()
    assert fake.searched == fake.fetched == 1
    assert result["chosen"]["title"] == "Группа крови"
    assert result["status"] == "needs_review"
    assert "Теги скачанного файла не совпадают" in result["error"]


async def test_explicit_russian_track_without_reuploads_takes_the_new_copy_with_a_warning(env):
    from app.jobs.download_items import MAYBE_CENSORED

    reups = explicit_catalog_with_reuploads(env, hitmoz_uploaded=date(2026, 5, 1), reuploaded=False)
    item = await download_one(env["client"], {"artist": "Кино", "title": "Группа крови"})
    assert item["status"] == "done", item
    assert item["provider"] == "hitmoz" and reups.searched == 1
    assert MAYBE_CENSORED in item["warnings"]
    texts = [x["text"] for x in (await env["client"].get(f"/api/downloads/{item['id']}")).json()["log"]]
    assert "Отложено как возможно цензурное: 1 файл из hitmoz" in texts
    assert "Ничего надёжного не нашлось — беру отложенные файлы" in texts


async def test_reuploads_in_the_russian_source_order_are_not_searched_twice(env):
    from app.config import SourcesCfg, get_settings
    from app.jobs.download_items import MAYBE_CENSORED

    reups = explicit_catalog_with_reuploads(env, hitmoz_uploaded=date(2026, 5, 1), reuploaded=False)
    get_settings().cfg.sources.ru = SourcesCfg().ru  # YouTube re-uploads are a regular source of Russian tracks
    item = await download_one(env["client"], {"artist": "Кино", "title": "Группа крови"})
    assert item["status"] == "done", item
    assert item["provider"] == "hitmoz" and MAYBE_CENSORED in item["warnings"]
    assert reups.searched == 1


async def test_explicit_russian_track_with_an_old_copy_skips_reuploads(env):
    reups = explicit_catalog_with_reuploads(env, hitmoz_uploaded=date(2024, 5, 1))
    item = await download_one(env["client"], {"artist": "Кино", "title": "Группа крови"})
    assert item["status"] == "done" and item["provider"] == "hitmoz"
    assert reups.searched == 0 and item["warnings"] == []


async def test_provider_search_groups(env):
    add_reuploads(env)

    async def providers(**group: str) -> list[str]:
        r = await env["client"].get("/api/search/providers", params={"q": "Кино - Группа крови", **group})
        assert r.status_code == 200, r.text
        return sorted({c["provider"] for c in r.json()["candidates"]})

    assert await providers() == ["hitmoz", "yt_reupload"]
    assert await providers(group="sources") == ["hitmoz"]
    assert await providers(group="reuploads") == ["yt_reupload"]


async def test_picked_reupload_gets_catalog_tags(env):
    add_reuploads(env)
    cand = {"provider": "yt_reupload", "provider_id": "r1", "artist": "кино", "title": "группа крови",
            "duration_s": 4, "page_url": "https://yt.test/watch?v=r1",
            "extra": {"reupload": True, "uncensored": True, "original_title": "группа крови – кино (без цензуры)"}}
    item = await download_one(env["client"], {"artist": "кино", "title": "группа крови", "candidate": cand})
    assert item["status"] == "done", item
    files = [f.relative_to(env["music"] / "library").as_posix() for f in (env["music"] / "library").rglob("*.mp3")]
    assert files == ["Кино/1988 - Группа крови/1-01 - Группа крови.mp3"]


async def test_liked_uncensored_file_goes_next_to_the_owned_censored_copy_and_takes_its_like(env):
    c, stars = env["client"], env["state"]["stars"]
    reups = add_reuploads(env)
    await like(c, "dz:100")
    r = await c.post("/api/downloads", json={"track_refs": ["dz:100"]})
    assert r.status_code == 200, r.text
    await drain_jobs()
    assert stars == ["nd0"] and env["fake"].fetched == 1  # the copy from hitmoz (censored, say) is liked

    # the uncensored re-upload picked in the search: that very file is downloaded, not "already in the library"
    cand = {"provider": "yt_reupload", "provider_id": "r1", "artist": "кино", "title": "группа крови",
            "duration_s": 4, "page_url": "https://yt.test/watch?v=r1",
            "extra": {"reupload": True, "uncensored": True}}
    r = await c.post("/api/downloads", json={"items": [{"artist": "кино", "title": "группа крови",
                                                        "candidate": cand}]})
    assert r.status_code == 200, r.text
    assert r.json()["already_owned"] == 0
    await drain_jobs()
    item = (await c.get("/api/downloads")).json()[0]
    assert item["status"] == "done" and item["warnings"] == [], item
    assert reups.fetched == 1 and item["nd_song_id"] == "nd1"
    files = sorted(f.name for f in (env["music"] / "library").rglob("*.mp3"))
    assert files == ["1-01 - Группа крови [v2].mp3", "1-01 - Группа крови.mp3"]  # the old version stays

    # «Понравившиеся» play the picked file: the ♥ moved over to it; the catalog track is that file now
    assert stars == ["nd1"]
    r = await c.get("/api/catalog/album/dz:10")
    assert r.json()["tracks"][0]["nd_song_id"] == "nd1"

    # the same file again: already in the library, nothing downloaded
    r = await c.post("/api/downloads", json={"items": [{"artist": "кино", "title": "группа крови",
                                                        "candidate": cand}]})
    assert r.json()["already_owned"] == 1
    await drain_jobs()
    assert reups.fetched == 1 and stars == ["nd1"]


async def test_no_catalog_record_needs_review_then_pick(env):
    c = env["client"]
    await c.post("/api/downloads", json={"items": [{"artist": "Неизвестный", "title": "Демо"}]})
    await drain_jobs()
    item = (await c.get("/api/downloads")).json()[0]
    assert item["status"] == "needs_review"
    detail = (await c.get(f"/api/downloads/{item['id']}")).json()
    assert detail["candidates"] and "караоке" not in detail["candidates"][0]["title"]
    r = await c.post(f"/api/downloads/items/{item['id']}/retry", json={"candidate_index": 0})
    assert r.status_code == 200, r.text
    await drain_jobs()
    item = (await c.get(f"/api/downloads/{item['id']}")).json()
    assert item["status"] == "done"
    files = list((env["music"] / "library").rglob("*.mp3"))
    assert [f.name for f in files] == ["Демо.mp3"]
    assert files[0].relative_to(env["music"] / "library").parts[0] == "_Без альбома"
    assert not (await c.get("/api/library/albums")).json()


async def test_upload_commit_and_album_edit(env, tmp_path):
    c = env["client"]
    files = []
    for i in range(3):
        p = make_mp3(tmp_path / f"song{i}.mp3", seconds=2)
        files.append(("files", (f"song{i}.mp3", p.read_bytes(), "audio/mpeg")))
    r = await c.post("/api/uploads", files=files)
    assert r.status_code == 200, r.text
    ups = r.json()
    assert [u["title"] for u in ups] == ["song0", "song1", "song2"]  # a file with no tags: named by its name
    assert all(u["match"]["state"] == "none" and u["single"] for u in ups)  # no artist: nothing to look for
    payload = {
        "tracks": [{"upload_id": u["id"], "title": f"Трек {i + 1}", "artist": "Я", "album_key": "mine", "track_no": i + 1}
                   for i, u in enumerate(ups)],
        "albums": [{"key": "mine", "title": "Мой альбом", "album_artist": "Я", "year": 2026}],
        "keep_in": "Загружено  сегодня",
    }
    r = await c.post("/api/uploads/commit", json=payload)
    assert r.status_code == 200, r.text
    (album_id,) = r.json()["album_ids"]
    assert r.json()["imported"] == 3
    # what was uploaded is kept together: a playlist of that name, made by the import
    kept = [p for p in (await c.get("/api/playlists")).json() if p["name"] == "Загружено сегодня"]
    assert len(kept) == 1 and kept[0]["song_count"] + kept[0]["pending_count"] == 3
    album_dir = env["music"] / "library" / "Я" / "2026 - Мой альбом"
    assert sorted(p.name for p in album_dir.iterdir()) == [
        "1-01 - Трек 1.mp3", "1-02 - Трек 2.mp3", "1-03 - Трек 3.mp3"]

    r = await c.patch(f"/api/library/albums/{album_id}", json={"title": "Переименован"})
    assert r.status_code == 200, r.text
    new_dir = env["music"] / "library" / "Я" / "2026 - Переименован"
    assert len(list(new_dir.glob("*.mp3"))) == 3 and not album_dir.exists()
    from app.library.tagger import read_tags

    assert read_tags(next(new_dir.glob("*.mp3")))["album"] == "Переименован"

    # move one track into a new custom album, then delete another to trash
    r = await c.post("/api/library/albums", json={"title": "Подборка", "album_artist": "Разные"})
    target = r.json()["id"]
    tracks = (await c.get(f"/api/library/albums/{album_id}")).json()["tracks"]
    r = await c.post("/api/library/tracks/move", json={"track_ids": [tracks[0]["id"]], "album_id": target})
    assert r.json()["track_count"] == 1
    r = await c.delete(f"/api/library/tracks/{tracks[1]['id']}")
    assert r.status_code == 200
    assert len(list(new_dir.glob("*.mp3"))) == 1
    assert list((env["music"] / ".trash").rglob("*.mp3"))


async def test_refs_expand_skips_dead_ref(env):
    c = env["client"]
    r = await c.post("/api/downloads", json={"track_refs": ["dz:999", "dz:100"]})
    assert r.status_code == 200, r.text
    assert r.json()["expanding"] is True and r.json()["queued"] == 0
    await drain_jobs()
    items = (await c.get("/api/downloads")).json()
    assert [(i["title"], i["status"]) for i in items] == [("Группа крови", "done")]


async def test_app_precache_of_a_track_is_no_listen(env, monkeypatch):
    """The app loads the next tracks of its queue ahead (`X-HomeMusic-Prefetch`): an economy import doesn't download
    them for it; a plain stream (and the app's `start` event, test_imports) is a listen."""
    import app.imports.core as imports

    heard: list[str] = []

    async def listened(user_id: int, ref: str) -> None:
        heard.append(ref)

    monkeypatch.setattr(imports, "listened", listened)
    c = env["client"]
    env["mock"].get("https://hm.test/get/1").mock(return_value=httpx.Response(
        200, content=env["src"].read_bytes(), headers={"content-type": "audio/mpeg"}))
    url = (await c.get("/api/listen", params={"ref": "dz:100"})).json()["stream_url"]
    assert (await c.get(url, headers={"X-HomeMusic-Prefetch": "1"})).status_code == 200
    assert heard == []
    assert (await c.get(url)).status_code == 200
    assert heard == ["dz:100"]


@pytest.mark.parametrize("by_hub_id", [False, True])
async def test_download_after_listening_takes_the_heard_file(env, by_hub_id):
    c, fake = env["client"], env["fake"]
    audio = env["mock"].get("https://hm.test/get/1").mock(return_value=httpx.Response(
        200, content=env["src"].read_bytes(), headers={"content-type": "audio/mpeg"}))
    ref = "dz:100"
    if by_hub_id:
        from app.db import session_scope
        from app.library.catalog_tracks import of_catalog
        from app.services import svc

        async with session_scope() as s:
            track = await of_catalog(s, await svc.deezer.get_track("100"))
            ref = f"lib:{track.id}"
    r = await c.get("/api/listen", params={"ref": ref})
    assert r.status_code == 200, r.text
    assert r.json()["kind"] == "full" and r.json()["page_url"] == "https://hm.test/song/1"
    assert fake.searched == 1
    # listened to: the stream was played (a pick alone, e.g. a prefetch of tracks on screen, doesn't count)
    assert (await c.get(r.json()["stream_url"], headers={"Range": "bytes=0-9"})).status_code in (200, 206)

    r = await c.post("/api/downloads", json={"track_refs": ["dz:100"]})
    assert r.status_code == 200, r.text
    await drain_jobs()
    items = (await c.get("/api/downloads")).json()
    assert [(i["status"], i["chosen"]["page_url"]) for i in items] == [("done", "https://hm.test/song/1")]
    assert fake.searched == 1 and fake.fetched == 0 and audio.call_count == 1

    # now owned: listening plays the library file
    r = await c.get("/api/listen", params={"ref": "dz:100"})
    assert r.json()["kind"] == "library"
    # the player says what the own file is and where it came from
    assert r.json()["source"] == "hitmoz" and r.json()["codec"] and r.json()["bitrate_kbps"]


async def like(c, ref: str, *, liked: bool = True) -> None:
    """♥ on a catalog track, as a page sets it: a like knows nothing of downloads."""
    r = await c.post("/api/star", json={"targets": [{"ref": ref}], "unstar": not liked})
    assert r.status_code == 200, r.text


async def test_liked_track_gets_its_star_in_navidrome_once_it_has_a_file(env):
    c, stars = env["client"], env["state"]["stars"]
    await like(c, "dz:100")
    assert stars == []  # no file: nothing for Navidrome to star yet
    body = (await c.get("/api/starred")).json()
    assert (body["song_ids"], body["refs"]) == ([], ["dz:100"])  # liked all the same

    r = await c.post("/api/downloads", json={"track_refs": ["dz:100"]})
    assert r.status_code == 200, r.text
    await drain_jobs()
    items = (await c.get("/api/downloads")).json()
    assert [(i["status"], i["nd_song_id"], i["quiet"]) for i in items] == [("done", "nd0", False)]
    assert stars == ["nd0"]
    body = (await c.get("/api/starred")).json()
    assert {k: body[k] for k in ("song_ids", "album_ids", "artist_ids", "refs")} == {
        "song_ids": ["nd0"], "album_ids": [], "artist_ids": [], "refs": []}
    assert [(x["target_type"], x["ref"], x["liked"]) for x in body["subjects"]] == [("track", "dz:100", True)]

    # a plain download stars nothing
    stars.clear()
    await c.post("/api/downloads", json={"track_refs": ["dz:100"]})
    await drain_jobs()
    assert stars == [] and env["fake"].fetched == 1


async def test_a_like_outlives_a_download_that_failed(env):
    c, stars = env["client"], env["state"]["stars"]
    env["fake"].cands = []  # no source has the track
    await like(c, "dz:100")
    await c.post("/api/downloads", json={"track_refs": ["dz:100"]})
    await drain_jobs()
    [item] = (await c.get("/api/downloads")).json()
    assert item["status"] == "needs_review" and stars == []
    assert (await c.get("/api/starred")).json()["refs"] == ["dz:100"]  # the ♥ is the track's, file or no file

    env["fake"].cands = found
    r = await c.post(f"/api/downloads/items/{item['id']}/retry", json={})
    assert r.status_code == 200, r.text
    await drain_jobs()
    item = (await c.get(f"/api/downloads/{item['id']}")).json()
    assert item["status"] == "done" and stars == [item["nd_song_id"]]


async def test_a_track_unliked_before_its_file_came_is_not_starred(env):
    c, stars = env["client"], env["state"]["stars"]
    await like(c, "dz:100")
    await like(c, "dz:100", liked=False)
    await c.post("/api/downloads", json={"track_refs": ["dz:100"]})
    await drain_jobs()
    [item] = (await c.get("/api/downloads")).json()
    assert item["status"] == "done" and stars == []


@pytest.mark.parametrize("primary", ["available", "blocked", "unavailable"])
async def test_download_uses_full_file_fallback_only_when_regular_source_fails(env, monkeypatch, primary):
    from unittest.mock import AsyncMock

    from app.providers.base import ProviderError
    from app.services import svc

    fallback = FakeProvider("soundcloud", lambda q: [
        # A short preview must never be imported as the full song.
        found(q)[0].model_copy(update={"provider": "soundcloud", "provider_id": "preview", "duration_s": 30}),
        found(q)[0].model_copy(update={"provider": "soundcloud", "provider_id": "full"}),
    ], src=env["src"])
    svc.providers["soundcloud"] = fallback
    if primary == "blocked":
        monkeypatch.setattr(env["fake"], "fetch", AsyncMock(side_effect=ProviderError("YouTube sign-in required")))
    elif primary == "unavailable":
        env["fake"].down = True

    c = env["client"]
    response = await c.post("/api/downloads", json={"track_refs": ["dz:100"]})
    assert response.status_code == 200, response.text
    await drain_jobs()
    [item] = (await c.get("/api/downloads")).json()
    assert item["status"] == "done", item
    assert fallback.searched == fallback.fetched == (0 if primary == "available" else 1)
    if primary != "available":
        assert item["provider"] == "soundcloud"
        assert item["chosen"]["provider_id"] == "full"


async def test_search_tracks_come_in_pages(env, monkeypatch):
    from app.services import svc

    # Deezer is intentionally demoted when clean catalogs are enabled; test its pagination path directly.
    monkeypatch.setattr(svc, "spotify", None)
    monkeypatch.setattr(svc, "musicbrainz", None)
    c = env["client"]
    r = await c.get("/api/search", params={"q": "Кино"})
    assert r.status_code == 200, r.text
    first = r.json()
    refs = [t["ref"] for t in first["tracks"]]
    assert refs[0] == "dz:100" and len(refs) == 24 and len(set(refs)) == 24  # the repeat is dropped
    assert first["tracks_next"] == 25 and first["albums"]

    r = await c.get("/api/search/tracks", params={"q": "Кино", "offset": first["tracks_next"]})
    assert r.status_code == 200, r.text
    page = r.json()
    assert [t["ref"] for t in page["tracks"]] == [f"dz:{200 + i}" for i in range(23, 29)]
    assert page["next_offset"] is None


@pytest.mark.parametrize("scope", ["catalog", "sources"])
async def test_search_stream_sends_matches_while_another_source_is_pending(env, monkeypatch, scope):
    from app.services import svc

    partial_sent = asyncio.Event()

    async def slow_search(*args, **kwargs):
        await partial_sent.wait()
        raise OSError("upstream unavailable")

    if scope == "catalog":
        from types import SimpleNamespace

        from app.catalog.models import SearchResults

        fast, slow, result_key = "yandex", "spotify", "tracks"
        tracks, _ = await svc.deezer.search_track_page("Кино - Группа крови", 0, 10)
        fast_results = SearchResults(tracks=tracks)

        async def fast_search(*args, **kwargs):
            return fast_results

        # Use clean catalogs (yandex + spotify): Deezer is intentionally skipped when clean catalogs are enabled.
        monkeypatch.setattr(svc, "yandex", SimpleNamespace(search=fast_search, aclose=svc.deezer.aclose))
        monkeypatch.setattr(svc, "musicbrainz", None)
        monkeypatch.setattr(svc.spotify, "search", slow_search)
    else:
        fast, slow, result_key = "hitmoz", "ytdlp", "candidates"
        svc.providers[slow] = FakeProvider(slow)
        monkeypatch.setattr(svc.providers[slow], "search", slow_search)

    async def capture(request_scope, receive, send):
        async def observe(message):
            await send(message)
            if message["type"] == "http.response.body" and message.get("body"):
                if json.loads(message["body"])["type"] == "partial":
                    partial_sent.set()

        await env["app"](request_scope, receive, observe)

    transport = httpx.ASGITransport(app=capture)
    async with httpx.AsyncClient(transport=transport, base_url="http://hub.test", cookies=env["client"].cookies) as c:
        r = await asyncio.wait_for(c.get("/api/search/stream", params={"q": "Кино - Группа крови", "scope": scope}), 5)

    assert r.status_code == 200 and r.headers["Content-Type"] == "application/x-ndjson"
    events = [json.loads(line) for line in r.text.splitlines()]
    assert events[0]["type"] == "sources"
    assert {"service": slow, "state": "searching"} in events[0]["data"]
    partial = next(i for i, event in enumerate(events) if event["type"] == "partial")
    assert {"type": "source", "data": {"service": fast, "state": "ready"}} in events[:partial]
    assert events[partial]["data"][result_key]
    assert {"type": "source", "data": {"service": slow, "state": "error"}} in events[partial + 1:]
    assert events[-1]["type"] == "done"
    assert events[-1]["data"][result_key] == events[partial]["data"][result_key]


async def test_search_keeps_the_sources_of_each_match(env, monkeypatch):
    from types import SimpleNamespace

    from app.catalog.models import CatalogAlbum, CatalogArtist, CatalogTrack, SearchResults
    from app.services import svc

    def catalog(source):
        artist = CatalogArtist(ref=f"{source}:1", source=source, id="1", name="TAK")
        album = CatalogAlbum(ref=f"{source}:2", source=source, id="2", artist_ref=artist.ref,
                             title="PPPP", artist=artist.name)
        track = CatalogTrack(ref=f"{source}:3", source=source, id="3", artist_ref=artist.ref, album_ref=album.ref,
                             title="PPPP", artist=artist.name, album_title=album.title, duration_s=180)
        return SearchResults(artists=[artist], albums=[album], tracks=[track])

    deezer, yandex, spotify = (catalog(source) for source in ("dz", "ym", "sp"))
    spotify.artists.append(CatalogArtist(ref="sp:4", source="sp", id="4", name="TAK"))
    spotify.tracks.append(spotify.tracks[0].model_copy(update={"ref": "sp:5", "id": "5", "title": "PPPP (Live)"}))

    async def deezer_search(*args, **kwargs):
        return deezer

    async def deezer_page(*args):
        return deezer.tracks, 25

    async def yandex_search(*args, **kwargs):
        return yandex

    async def spotify_search(*args, **kwargs):
        return spotify

    monkeypatch.setattr(svc.deezer, "search", deezer_search)
    monkeypatch.setattr(svc.deezer, "search_track_page", deezer_page)
    monkeypatch.setattr(svc, "yandex", SimpleNamespace(search=yandex_search, aclose=svc.deezer.aclose))
    monkeypatch.setattr(svc, "musicbrainz", None)
    monkeypatch.setattr(svc.spotify, "search", spotify_search)
    c = env["client"]
    r = await c.get("/api/search/stream", params={"q": "TAK"})
    assert r.status_code == 200, r.text
    result = json.loads(r.text.splitlines()[-1])["data"]
    # Deezer is intentionally demoted from primary search when clean catalogs (Spotify/Yandex) are enabled.
    full = ["spotify", "yandex"]
    assert [(a["ref"], a["found_in"]) for a in result["artists"]] == [("sp:1", full), ("sp:4", ["spotify"])]
    assert [(a["ref"], a["found_in"]) for a in result["albums"]] == [("sp:2", full)]
    assert [(t["ref"], t["found_in"]) for t in result["tracks"]] == [("sp:3", full), ("sp:5", ["spotify"])]
    assert result["tracks"][0]["spotify_id"] == "3"
    # With clean catalogs disabled, track paging falls back to Deezer.
    monkeypatch.setattr(svc, "spotify", None)
    monkeypatch.setattr(svc, "yandex", None)
    page = (await c.get("/api/search/tracks", params={"q": "TAK", "offset": 25})).json()
    assert page["tracks"][0]["found_in"] == ["deezer"]


async def add_unlinked(path: str, title: str, album: str = "Альбом", artist: str = "Артист") -> int:
    import uuid

    from app.db import session_scope
    from app.matching.normalize import fingerprint

    async with session_scope() as s:
        t = filed_track(uid=str(uuid.uuid4()), path=path, artist=artist, title=title, album=album, duration_s=4,
                  fingerprint=fingerprint(artist, title))
        s.add(t)
        await s.flush()
        return t.id


async def test_a_decomposed_title_is_linked_by_its_album(env):
    """Navidrome finds nothing by «и» + U+0306 (a «й» some sources send decomposed); the album finds the song."""
    from app.db import session_scope
    from app.jobs.nd_scan import link_unlinked
    from app.models.library import Track

    title = "Мой путь".replace("й", "й")
    path = "Артист/2020 - Альбом/1-01 - " + title + ".mp3"
    tid = await add_unlinked(path, title)
    song = {"id": "ndZ", "title": "Мой путь", "album": "Альбом", "path": "/music/" + path, "duration": 4}
    asked: list[str] = []

    class Nd:
        async def search3(self, q: str, song_count: int = 20) -> dict:
            asked.append(q)
            return {"song": [song] if q == "Альбом" else []}

    assert await link_unlinked(Nd()) == 1
    assert asked == ["Мой путь", "Альбом"]  # the title asked in NFC first
    async with session_scope() as s:
        assert (await s.get(Track, tid)).nd_song_id == "ndZ"


async def test_a_song_of_the_same_title_album_and_length_is_not_another_files(env):
    """Two artists' «Run Rabbit», singles both, of one length: Navidrome has scanned one of them only. The other
    file is not given that one's song — it waits for its own; a song is one file, whose path it is."""
    from app.db import session_scope
    from app.jobs.nd_scan import link_unlinked
    from app.models.library import Track

    mollie = "Mollie Elizabeth/Run Rabbit/1-01 - Run Rabbit.mp3"
    alt = "ALT BLK ERA/2025 - Run Rabbit/1-01 - Run Rabbit.mp3"
    first = await add_unlinked(mollie, "Run Rabbit", album="Run Rabbit", artist="Mollie Elizabeth")
    second = await add_unlinked(alt, "Run Rabbit", album="Run Rabbit", artist="ALT BLK ERA")
    songs = [{"id": "ndM", "title": "Run Rabbit", "album": "Run Rabbit", "path": "/music/" + mollie, "duration": 4}]

    class Nd:
        async def search3(self, q: str, song_count: int = 20) -> dict:
            return {"song": list(songs)}

    assert await link_unlinked(Nd()) == 1
    async with session_scope() as s:
        assert (await s.get(Track, first)).nd_song_id == "ndM" and (await s.get(Track, second)).nd_song_id is None
    songs.append({"id": "ndA", "title": "Run Rabbit", "album": "Run Rabbit", "path": "/music/" + alt, "duration": 4})
    assert await link_unlinked(Nd()) == 1  # scanned now: its own song
    async with session_scope() as s:
        assert (await s.get(Track, second)).nd_song_id == "ndA"


@pytest.mark.parametrize("reported", [
    "/music/Other/Kizaru/Album/Song.mp3",
    "/music-archive/Kizaru/Album/Song.mp3",
    "Other/Kizaru/Album/Song.mp3",
])
async def test_navidrome_rejects_same_path_suffix_in_another_folder(env, reported):
    from app.db import session_scope
    from app.jobs.nd_scan import link_unlinked
    from app.models.library import Track

    rel = "Kizaru/Album/Song.mp3"
    tid = await add_unlinked(rel, "Song")
    songs = [{"id": "wrong", "path": reported}, {"id": "right", "path": "/music/" + rel}]

    class Nd:
        async def search3(self, q, song_count):
            return {"song": songs}

    assert await link_unlinked(Nd()) == 1
    async with session_scope() as s:
        assert (await s.get(Track, tid)).nd_song_id == "right"


async def test_navidrome_links_another_path_spelling_only_for_the_same_file(env):
    from app.db import session_scope
    from app.jobs.nd_scan import link_unlinked
    from app.library.layout import library_abs
    from app.models.library import Track

    rel = "Kizaru/Album/Song.mp3"
    alternate = "kizaru/Album/Song.mp3"
    file, other = library_abs(rel), library_abs(alternate)
    file.parent.mkdir(parents=True)
    file.write_bytes(b"audio")
    if not other.exists():  # simulate both spellings reaching the same file on a case-sensitive test host
        other.parent.mkdir(parents=True)
        other.hardlink_to(file)
    tid = await add_unlinked(rel, "Song")

    class Nd:
        async def search3(self, q, song_count):
            return {"song": [{"id": "nd-same", "path": "/music/" + alternate}]}

    assert await link_unlinked(Nd()) == 1
    async with session_scope() as s:
        assert (await s.get(Track, tid)).nd_song_id == "nd-same"


async def test_navidrome_does_not_link_two_distinct_files_with_case_variant_paths(env):
    from app.jobs.nd_scan import link_unlinked
    from app.library.layout import library_abs

    rel = "Kizaru/Album/Song.mp3"
    alternate = "kizaru/Album/Song.mp3"
    file, other = library_abs(rel), library_abs(alternate)
    file.parent.mkdir(parents=True)
    file.write_bytes(b"one")
    if other.exists():
        pytest.skip("Case-insensitive filesystem")
    other.parent.mkdir(parents=True)
    other.write_bytes(b"two")
    await add_unlinked(rel, "Song")

    class Nd:
        async def search3(self, q, song_count):
            return {"song": [{"id": "nd-other", "path": "/music/" + alternate}]}

    assert await link_unlinked(Nd()) == 0


async def test_navidrome_does_not_bind_a_path_that_changed_during_search(env):
    from sqlalchemy import select

    from app.db import session_scope
    from app.jobs.nd_scan import link_unlinked
    from app.library.layout import lock_library
    from app.models.library import TrackFile

    old_path = "Artist/Old/Song.mp3"
    moved_path = "Artist/New/Song.mp3"
    track_id = await add_unlinked(old_path, "Song")

    class Nd:
        async def search3(self, q, song_count):
            async with session_scope() as s:
                await lock_library(s)
                file = await s.scalar(select(TrackFile).where(TrackFile.track_id == track_id))
                file.path = moved_path
            return {"song": [{"id": "stale", "path": "/music/" + old_path}]}

    assert await link_unlinked(Nd()) == 0
    async with session_scope() as s:
        file = await s.scalar(select(TrackFile).where(TrackFile.track_id == track_id))
        assert (file.path, file.nd_song_id) == (moved_path, None)


@pytest.mark.parametrize("confirmed_target,moved_owner", [(False, False), (True, False), (True, True)])
async def test_navidrome_checks_the_owner_before_transferring_a_binding(env, confirmed_target, moved_owner):
    from sqlalchemy import select

    from app.db import session_scope
    from app.jobs.nd_scan import link_unlinked
    from app.library.layout import lock_library
    from app.models.library import TrackFile

    target_path, owner_path = "Artist/Target/Song.mp3", "Artist/Other/Song.mp3"
    target = await add_unlinked(target_path, "Target")
    owner = await add_unlinked(owner_path, "Other track")
    async with session_scope() as s:
        file = await s.scalar(select(TrackFile).where(TrackFile.track_id == owner))
        file.nd_song_id = "nd-song"

    class Nd:
        async def search3(self, q, song_count):
            return {"song": [{"id": "nd-song", "path": "/music/" + target_path}]}

        async def get_song(self, song_id):
            assert song_id == "nd-song"
            if moved_owner:
                async with session_scope() as s:
                    await lock_library(s)
                    file = await s.scalar(select(TrackFile).where(TrackFile.track_id == owner))
                    file.path = "Artist/Moved/Song.mp3"
            return {"path": "/music/" + (target_path if confirmed_target else owner_path)}

    transferred = confirmed_target and not moved_owner
    assert await link_unlinked(Nd()) == int(transferred)
    async with session_scope() as s:
        bound = await s.scalar(select(TrackFile.track_id).where(TrackFile.nd_song_id == "nd-song"))
        assert bound == (target if transferred else owner)


async def test_a_track_navidrome_never_finds_stops_the_scans_after_a_few_passes(env):
    from sqlalchemy import func, select

    from app.db import session_scope
    from app.jobs.download_items import SCAN_PASSES
    from app.jobs.scan_schedule import enqueue_scan
    from app.models.system import Job

    await add_unlinked("Нет/Такого/файла.mp3", "Призрак")
    async with session_scope() as s:
        await enqueue_scan(s)

    await drain_jobs(max_rounds=3 * SCAN_PASSES)

    async with session_scope() as s:
        scans = (await s.execute(select(Job.status, func.count()).where(Job.kind == "nd_scan").group_by(Job.status))).all()
    assert dict(scans) == {"done": 1 + SCAN_PASSES}
    assert env["state"]["scans"] == 1 + SCAN_PASSES


async def test_search_finds_what_the_library_has(env):
    """The search lists the library's own songs that match — with what their file is; a track the Hub only knows of
    (liked, not downloaded) is not among them."""
    c = env["client"]
    assert (await c.get("/api/search", params={"q": "Группа крови"})).json()["library"] == []
    await like(c, "dz:100")  # the Hub knows the track now, and has no file of it
    r = await c.get("/api/search", params={"q": "Группа крови"})
    assert r.status_code == 200 and r.json()["library"] == [], r.text

    await download_one(c, {"artist": "Кино", "title": "Группа крови"})
    for q in ("Группа крови", "группа КРОВИ", "кино"):  # Cyrillic of another case goes the slow way round
        r = await c.get("/api/search", params={"q": q})
        assert r.status_code == 200, r.text
        (own,) = r.json()["library"]
        assert (own["title"], own["nd_song_id"], own["source"]) == ("Группа крови", "nd0", "hitmoz")
        assert own["path"].endswith("1-01 - Группа крови.mp3") and own["bitrate_kbps"]
        # it is a track among the tracks — the first of them — and the catalog's record of the same song is not beside it
        first, *rest = r.json()["tracks"]
        assert (first["title"], first["owned"], first["nd_song_id"]) == ("Группа крови", True, "nd0")
        assert all(x.get("nd_song_id") != "nd0" for x in rest)


async def test_a_file_tells_how_it_came(env):
    """A downloaded track's file is in the journal of its files, as come by its download — whose own journal of
    steps is read by the file."""
    c = env["client"]
    item = await download_one(c, {"artist": "Кино", "title": "Группа крови"})
    assert item["status"] == "done", item
    got = (await c.get(f"/api/library/tracks/{item['track_id']}/files")).json()
    assert (got["artist"], got["title"]) == ("Кино", "Группа крови")
    [f] = got["files"]
    assert f["source"] == "hitmoz" and f["main"] and f["download_id"] == item["id"]
    assert [(e["kind"], e["why"], e["file_id"]) for e in got["events"]] == [("added", "download", f["id"])]
    steps = (await c.get(f"/api/library/tracks/{item['track_id']}/files/{f['id']}/steps")).json()
    assert steps["download_id"] == item["id"]
    assert steps["steps"][0]["text"].startswith("Запрос") and steps["steps"][-1]["kind"] == "ok"
    assert (await c.get("/api/library/tracks/99999/files")).status_code == 404
    r = (await c.get("/api/listen", params={"ref": f"nd:{item['nd_song_id']}"})).json()
    assert r["kind"] == "library" and r["track_id"] == item["track_id"]


async def test_an_album_is_said_once_for_its_files(env, tmp_path):
    """The files of an album get its name, artist and year from the album of the request, whatever each file says;
    the picture inside one of them is the album's cover."""
    c = env["client"]
    files = []
    for i in range(2):
        p = make_mp3(tmp_path / f"a{i}.mp3", seconds=2)
        files.append(("files", (f"Кто - Песня {i}.mp3", p.read_bytes(), "audio/mpeg")))
    ups = (await c.post("/api/uploads", files=files)).json()
    assert [(u["artist"], u["title"]) for u in ups] == [("Кто", "Песня 0"), ("Кто", "Песня 1")]  # read out of the names
    payload = {
        "albums": [{"key": "k", "title": "Сборник", "album_artist": "Кто", "year": 2020}],
        "tracks": [{"upload_id": u["id"], "title": u["title"], "artist": u["artist"], "album_key": "k", "track_no": i + 1}
                   for i, u in enumerate(ups)],
    }
    r = await c.post("/api/uploads/commit", json=payload)
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["imported"] == 2 and len(out["album_ids"]) == 1 and out["unsure"] == 0
    album = (await c.get(f"/api/library/albums/{out['album_ids'][0]}")).json()
    assert (album["title"], album["album_artist"], album["year"]) == ("Сборник", "Кто", 2020)
    assert sorted(t["track_no"] for t in album["tracks"]) == [1, 2]


async def test_the_search_of_the_library_looks_through_what_the_listener_keeps(env):
    """«Библиотека» is searched through the tracks of the listener's playlists — a track nobody put anywhere is not
    found there, however well the library has it."""
    c = env["client"]
    await download_one(c, {"artist": "Кино", "title": "Группа крови"})
    assert (await c.get("/api/search/mine", params={"q": "группа"})).json() == {"artists": [], "tracks": []}
    (own,) = (await c.get("/api/search", params={"q": "Группа крови"})).json()["library"]
    p = (await c.post("/api/playlists", json={"name": "Моё"})).json()
    assert (await c.post(f"/api/playlists/{p['id']}/add", json={"track_ids": [own["id"]]})).status_code == 200
    got = (await c.get("/api/search/mine", params={"q": "gruppa krovi"})).json()  # Latin for Cyrillic, as everywhere
    assert [t["title"] for t in got["tracks"]] == ["Группа крови"] and got["artists"] == []
