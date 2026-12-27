"""Lyrics: the formats, the order of the sources, the cache in the database, the API. The sources are fakes
(`providers.PROVIDERS`); what each real one parses is checked on samples of its format."""

from __future__ import annotations

import uuid

import httpx
import pytest
import respx

from tests.support import app_client, by_songs, filed_track, offline_respx, tids

LRC = "[ti:Song]\n[00:01.50]первая\n[00:03.00][00:09.00]припев\n[00:05.25]<00:05.25>два <00:05.90>слова\n"


def test_lrc_lines_repeats_and_word_stamps():
    from app.lyrics import parse

    lines = parse.parse_lrc(LRC)
    assert [(x["t"], x["text"]) for x in lines] == [(1500, "первая"), (3000, "припев"), (5250, "два слова"), (9000, "припев")]
    assert lines[2]["words"] == [{"t": 5250, "text": "два "}, {"t": 5900, "text": "слова"}]
    assert parse.kind_of(lines, None) == "word" and parse.kind_of(lines[:2], None) == "synced"
    assert parse.kind_of(None, "text") == "plain" and parse.kind_of(None, " ") == "none"
    assert parse.plain_of(lines[:2], None) == "первая\nприпев"
    assert not parse.has_timestamps("just a text") and parse.has_timestamps(LRC)


def test_netease_and_lrclib_formats():
    from app.lyrics import parse

    # NetEase: JSON credit lines and «作词 : …» lines head the text and are not sung
    lrc = '{"t":0,"c":[{"tx":"作词: "},{"tx":"x"}]}\n[00:00.00]作词 : A\n[00:01.00]作曲 : B\n[00:07.71]ちょけろ\n[00:08.81]ちょけろ'
    assert [x["t"] for x in parse.parse_lrc(lrc)] == [7710, 8810]
    yrc = "[100,900](100,400,0)He(500,500,0)llo\n[2000,500](2000,500,0)x"
    lines = parse.parse_yrc(yrc)
    assert lines[0] == {
        "t": 100,
        "end": 1000,
        "text": "Hello",
        "words": [
            {"t": 100, "end": 500, "text": "He", "part": True},
            {"t": 500, "end": 1000, "text": "llo"},
        ],
    }
    assert lines[1]["words"] == [{"t": 2000, "end": 2500, "text": "x"}]
    doc = {"lines": [{"text": "a b", "start_ms": 10, "end_ms": 90, "words": [{"text": "a ", "start_ms": 10}, {"text": "b", "start_ms": 50}]},
                     {"text": "one", "start_ms": 100, "words": [{"text": "one", "start_ms": 100}]}, {"text": " ", "start_ms": 5}]}
    lines = parse.parse_lyricsfile(doc)
    assert [x["text"] for x in lines] == ["a b", "one"] and len(lines[0]["words"]) == 2 and "words" not in lines[1]


def test_a_long_text_follows_the_audio_as_collapsed_quotes():
    from app.telegram import lyrics_messages

    assert lyrics_messages("") == (None, [])
    caption, after = lyrics_messages("a <b>\nline")
    assert caption == "<blockquote expandable>a &lt;b&gt;\nline</blockquote>" and after == []
    caption, after = lyrics_messages("x" * 980, caption_room=1000)
    assert caption is None and after == ["<blockquote expandable>" + "x" * 980 + "</blockquote>"]
    caption, after = lyrics_messages("\n".join(f"line {i} " + "x" * 60 for i in range(400)))
    assert caption is None and len(after) == 3 and all(len(m) <= 4096 for m in after) and after[-1].endswith("…</blockquote>")


@pytest.fixture
async def env(hub_env, monkeypatch):
    from app.lyrics import providers
    from app.main import create_app

    calls: list[str] = []
    answers: dict[str, object] = {}

    def fake(source):
        async def ask(q):
            calls.append(source)
            a = answers.get(source)
            if isinstance(a, Exception):
                raise a
            return a
        return ask

    monkeypatch.setattr(providers, "PROVIDERS", {s: fake(s) for s in providers.ORDER})
    app = create_app()
    async with app.router.lifespan_context(app):
        with offline_respx() as mock:
            mock.route(host="navidrome.test").mock(return_value=httpx.Response(200, json={"subsonic-response": {
                "status": "ok", "version": "1.16.1", "user": {"adminRole": True}}}))
            async with app_client(app) as client:
                yield {"client": client, "calls": calls, "answers": answers}


async def add_track(nd_song_id: str = "nd1") -> int:
    from app.db import session_scope
    from app.matching.normalize import fingerprint

    async with session_scope() as s:
        t = filed_track(uid=str(uuid.uuid4()), path=f"Кино/{nd_song_id}.mp3", nd_song_id=nd_song_id, artist="Кино, Гость",
                  title="Группа крови", duration_s=245, fingerprint=fingerprint("Кино", nd_song_id))
        s.add(t)
        await s.flush()
        return t.id


async def test_sources_in_order_then_the_database(env):
    from app.lyrics.providers import Found

    c, calls, answers = env["client"], env["calls"], env["answers"]
    track_id = await add_track()
    assert (await c.get("/api/lyrics", params={"ref": "dz:404"})).json()["track_id"] is None  # nobody knows the song

    # a plain text is passed over while a later source has a timed one; a failing source is skipped
    answers.update(lrclib=RuntimeError("down"), netease=Found("netease", lines=[{"t": 1000, "text": "строка"}]),
                   ovh=Found("ovh", plain="просто текст"))
    r = (await c.get("/api/lyrics", params={"nd_song_id": "nd1"})).json()
    assert (r["track_id"], r["kind"], r["source"], r["source_title"]) == (track_id, "synced", "netease", "NetEase")
    # the sources that may have the words timed are still asked; one that only has synced/plain texts after netease is skipped
    assert r["lines"] == [{"t": 1000, "text": "строка", "end": None, "words": None, "opposite": False, "bg": None}]
    assert "ovh" not in calls and "genius" not in calls and "qqmusic" not in calls and "netease" in calls

    calls.clear()
    assert (await c.get("/api/lyrics", params={"nd_song_id": "nd1"})).json()["kind"] == "synced"
    assert calls == []  # the second time it comes from the database

    # the search inside the texts: any case, the line that has the words; `%` is a character, not a wildcard
    hits = (await c.get("/api/lyrics/search", params={"q": "СТРОК"})).json()
    assert hits == [{"track_id": track_id, "nd_song_id": "nd1", "ref": None, "line": "строка"}]
    assert (await c.get("/api/lyrics/search", params={"q": "нет такого"})).json() == []
    assert (await c.get("/api/lyrics/search", params={"q": "%"})).json() == []
    assert (await c.get("/api/lyrics/search", params={"q": "с"})).json() == []  # one letter is not a search

    r = (await c.post("/api/lyrics/offset", json={"track_id": track_id, "offset_ms": -400})).json()
    assert r["offset_ms"] == -400
    assert (await c.post("/api/lyrics/offset", json={"track_id": track_id, "offset_ms": 99_999})).status_code == 422


async def test_not_found_is_remembered_and_a_choice_is_kept(env):
    from app.lyrics.providers import ORDER, Found

    c, calls, answers = env["client"], env["calls"], env["answers"]
    track_id = await add_track()
    r = (await c.get("/api/lyrics", params={"nd_song_id": "nd1"})).json()
    assert r["kind"] == "none" and len(calls) == len(ORDER)
    calls.clear()
    assert (await c.get("/api/lyrics", params={"nd_song_id": "nd1"})).json()["kind"] == "none" and calls == []

    answers.update(lrclib=Found("lrclib", lines=[{"t": 0, "text": "a"}]), ovh=Found("ovh", plain="b\nc"))
    assert (await c.get("/api/lyrics/candidates", params={"track_id": track_id})).json() == []
    for source in ("lrclib", "ovh"):
        await c.get("/api/lyrics/probe", params={"track_id": track_id, "source": source, "refresh": True})
    found = (await c.get("/api/lyrics/candidates", params={"track_id": track_id})).json()
    assert [(x["source"], x["kind"], x["preview"]) for x in found] == [("lrclib", "synced", "a"), ("ovh", "plain", "b\nc")]

    # «Другой вариант» asks each source on its own: what it has, or that it failed, and how long it took
    assert [x["id"] for x in (await c.get("/api/lyrics/sources")).json()] == ORDER
    r = (await c.get("/api/lyrics/probe", params={"track_id": track_id, "source": "ovh"})).json()
    assert (r["status"], r["kind"], r["preview"], r["source_title"]) == ("found", "plain", "b\nc", "lyrics.ovh") and r["seconds"] >= 0
    assert (await c.get("/api/lyrics/probe", params={"track_id": track_id, "source": "netease"})).json()["status"] == "none"
    answers["netease"] = RuntimeError("down")
    assert (await c.get("/api/lyrics/probe", params={"track_id": track_id, "source": "netease", "refresh": True})).json()["status"] == "error"
    answers.pop("netease")
    assert (await c.get("/api/lyrics/probe", params={"track_id": track_id, "source": "bogus"})).status_code == 400

    r = (await c.post("/api/lyrics/choose", json={"track_id": track_id, "source": "ovh"})).json()
    assert (r["kind"], r["source"], r["plain"], r["pinned"]) == ("plain", "ovh", "b\nc", True)
    assert (await c.post("/api/lyrics/choose", json={"track_id": track_id, "source": "netease"})).status_code == 404
    r = (await c.post("/api/lyrics/choose", json={"track_id": track_id, "source": None})).json()
    assert (r["kind"], r["pinned"]) == ("none", True)  # «no lyrics for this track» stays
    r = (await c.post("/api/lyrics/reset", json={"track_id": track_id})).json()
    assert (r["kind"], r["source"], r["pinned"]) == ("synced", "lrclib", False)  # «Вернуть текст»: found again


async def test_saved_lyrics_survive_source_updates_and_can_be_selected_offline(env):
    from app.lyrics.providers import Found

    c, calls, answers = env["client"], env["calls"], env["answers"]
    track = await add_track()
    probe = {"track_id": track, "source": "lrclib"}
    answers["lrclib"] = Found("lrclib", lines=[{"t": 1000, "text": "Старый текст"}])
    first = (await c.get("/api/lyrics/probe", params=probe)).json()["variant_id"]
    calls.clear()
    second = (await c.get("/api/lyrics/probe", params=probe)).json()
    assert second["cached"] and second["variant_id"] == first and not calls
    answers["lrclib"] = Found("lrclib", lines=[{"t": 1500, "text": "Новый текст"}])
    updated = (await c.get("/api/lyrics/probe", params={**probe, "refresh": True})).json()
    assert updated["variant_id"] != first and calls == ["lrclib"]
    await c.get("/api/lyrics/probe", params={**probe, "refresh": True})
    variants = (await c.get("/api/lyrics/variants", params={"track_id": track})).json()
    assert [v["variant_id"] for v in variants] == [updated["variant_id"], first]
    answers["lrclib"] = RuntimeError("offline")
    calls.clear()
    selected = (await c.post("/api/lyrics/choose", json={"track_id": track, "variant_id": first})).json()
    assert selected["lines"] == [{"t": 1000, "text": "Старый текст", "end": None, "words": None}] and not calls
    other = await add_track("nd2")
    assert (await c.post("/api/lyrics/choose", json={"track_id": other, "variant_id": first})).status_code == 404


async def test_corrected_text_reuses_unchanged_translation_and_manual_lines(env, monkeypatch):
    from app.db import session_scope
    from app.lyrics import archive, translate
    from app.lyrics.providers import Found

    c, answers = env["client"], env["answers"]
    track = await add_track()
    before = [f"An ordinary song line {i}" for i in range(10)]
    before[5] = "He heard a d*** noise"
    answers["lrclib"] = Found("lrclib", plain="\n".join(before))
    asked = []

    async def llm(lines, target, **kw):
        asked.append(list(lines))
        return [f"{target}: {line}" for line in lines]

    monkeypatch.setattr(translate, "llm", llm)
    original = (await c.get("/api/lyrics", params={"nd_song_id": "nd1"})).json()["variant_id"]
    q = {"track_id": track, "lang": "ru", "variant_id": original}
    await c.get("/api/lyrics/translation", params=q)
    await c.put("/api/lyrics/translation/line", json={**q, "index": 1, "text": "Исправлено вручную"})

    after = before.copy()
    after[5] = "He heard a damn noise"
    async with session_scope() as s:
        corrected = (await archive.keep(s, track, "hub", "plain", None, "\n".join(after), parent_id=original,
                                        details={"patch": {"replace": {"5": ["damn"]}}})).id
    asked.clear()
    r = (await c.get("/api/lyrics/translation", params={**q, "variant_id": corrected})).json()
    assert asked == [after[3:8]]
    assert r["lines"][1] == "Исправлено вручную" and r["edited"] == [1]
    assert r["lines"][5] == "ru: He heard a damn noise"
    assert (await c.get("/api/lyrics/translation", params=q)).json()["lines"][5] == "ru: He heard a d*** noise"


async def test_settings_order_and_the_background_scan(env):
    from sqlalchemy import select

    from app.db import session_scope
    from app.jobs.queue import run_job
    from app.lyrics.providers import ORDER, Found
    from app.models.system import Job

    c, calls, answers = env["client"], env["calls"], env["answers"]
    await add_track("nd1")
    await add_track("nd2")
    r = (await c.get("/api/lyrics/settings")).json()
    assert [x["id"] for x in r["sources"]] == ORDER and r["on_add"] and r["retry_days"] == 7
    assert r["stats"] == {"total": 2, "word": 0, "synced": 0, "plain": 0, "none": 0, "unchecked": 2}

    r = (await c.put("/api/lyrics/settings", json={"sources": [{"id": "ovh", "on": True}, {"id": "lrclib", "on": False},
                                                              {"id": "bogus", "on": True}], "retry_days": 30, "on_add": False})).json()
    expected = [("ovh", True), ("lrclib", False)] + [(s, True) for s in ORDER if s not in ("ovh", "lrclib")]
    assert [(x["id"], x["on"]) for x in r["sources"]] == expected
    assert r["retry_days"] == 30 and r["on_add"] is False

    answers["ovh"] = Found("ovh", plain="text")
    assert (await c.post("/api/lyrics/scan")).status_code == 200  # the admin's own scan runs with `on_add` off
    async with session_scope() as s:
        job = (await s.execute(select(Job).where(Job.kind == "lyrics_scan"))).scalar_one()
        job.status = "running"
    await run_job(job)
    assert "lrclib" not in calls and calls.count("ovh") == 2  # a source switched off is not asked
    assert (await c.get("/api/lyrics/settings")).json()["stats"] == {"total": 2, "word": 0, "synced": 0, "plain": 2, "none": 0, "unchecked": 0}


async def test_one_scan_at_a_time_and_after_a_transfer(env):
    from sqlalchemy import select

    from app.db import session_scope
    from app.jobs.queue import PRIORITY_IMPORT, RetryLater
    from app.lyrics import service
    from app.models.system import Job

    await add_track("nd1")
    async with session_scope() as s:
        await service.enqueue_scan_once(s)
        first = (await s.execute(select(Job).where(Job.kind == "lyrics_scan"))).scalar_one()
        first.status = "running"
        assert first.priority < PRIORITY_IMPORT  # the words wait for the tracks a transfer brings
    async with session_scope() as s:
        await service.enqueue_scan_once(s)  # queued while the first reads: it waits its turn
        second = (await s.execute(select(Job).where(Job.kind == "lyrics_scan", Job.status == "queued"))).scalar_one()
        second.status = "running"
    with pytest.raises(RetryLater):
        await service.handle_scan(second)
    assert not env["calls"]


def test_the_language_of_a_text_is_told_by_its_letters():
    from app.lyrics.translate import detect

    assert detect("あぁ 逃げ出した猫の後を追いかけて\n天気が良い") == "ja"
    assert detect("天气很好 我们一起走") == "zh" and detect("사랑해요 그대를") == "ko"
    assert detect("Тёплое место, но улицы ждут") == "ru" and detect("Ще не вмерла України і слава, і воля її") == "uk"
    assert detect("And I could leave it on a shelf, or keep it to myself, you know") == "en"
    assert detect("Je ne regrette rien, ni le bien qu'on m'a fait") is None  # Latin, not English: not told
    assert detect("♪ 123") is None
    # a Japanese song with an English hook is Japanese
    assert detect("君はふてぶてしくつぶやいた\n" * 6 + "oh baby") == "ja"


async def test_a_translation_is_made_once_kept_per_language_and_corrected_by_hand(env, monkeypatch):
    from app.lyrics import translate
    from app.lyrics.providers import Found

    c, answers = env["client"], env["answers"]
    track_id = await add_track()
    asked: list[tuple[str, str, list[str]]] = []
    version = {"n": 0}

    async def fake_llm(lines, target, **kw):
        asked.append(("llm", target, list(lines)))
        if target == "de":
            raise translate.TranslateError("ИИ не ответил вовремя")
        prefix = f"v{version['n']}-{target}" if version["n"] else target
        return [f"{prefix}:{x}" for x in lines]

    monkeypatch.setattr(translate, "llm", fake_llm)
    answers["lrclib"] = Found("lrclib", lines=[{"t": 0, "text": "君はつぶやいた"}, {"t": 5, "text": ""},
                                                 {"t": 9, "text": "猫の後を"}, {"t": 12, "text": "君はつぶやいた"}])
    r = (await c.get("/api/lyrics/translation", params={"track_id": track_id, "lang": "ru"})).json()
    assert (r["status"], r["detected"], r["provider"], r["provider_title"]) == ("ready", "ja", "llm", "ИИ Хаба")
    assert r["lines"] == ["ru:君はつぶやいた", "", "ru:猫の後を", "ru:君はつぶやいた"]  # line for line; empty stays empty
    assert asked == [("llm", "ru", ["君はつぶやいた", "猫の後を"])]  # a repeated line is sent once

    asked.clear()
    assert (await c.get("/api/lyrics/translation", params={"track_id": track_id, "lang": "ru"})).json()["lines"] == r["lines"]
    assert asked == []  # the second time it comes from the database
    # LLM error surfaces cleanly as 502
    assert (await c.get("/api/lyrics/translation", params={"track_id": track_id, "lang": "de"})).status_code == 502
    # the song's own language, and a language the listener reads, are left alone — unless asked
    assert (await c.get("/api/lyrics/translation", params={"track_id": track_id, "lang": "ja"})).json()["status"] == "same"
    q = {"track_id": track_id, "lang": "en", "skip": "ja,ru"}
    assert (await c.get("/api/lyrics/translation", params=q)).json()["status"] == "skipped"
    assert (await c.get("/api/lyrics/translation", params={**q, "force": True})).json()["status"] == "ready"
    assert (await c.get("/api/lyrics/translation", params={"track_id": track_id, "lang": "xx"})).status_code == 400

    # a line corrected by hand stays through a new translation
    r = (await c.put("/api/lyrics/translation/line", json={"track_id": track_id, "lang": "ru", "index": 2, "text": " вслед за котом "})).json()
    assert r["lines"][2] == "вслед за котом" and r["edited"] == [2]
    version["n"] = 2
    r = (await c.post("/api/lyrics/translation/redo", json={"track_id": track_id, "lang": "ru", "provider": "llm"})).json()
    assert (r["provider"], r["lines"][0], r["lines"][2], r["edited"]) == ("llm", "v2-ru:君はつぶやいた", "вслед за котом", [2])
    assert (await c.post("/api/lyrics/translation/redo", json={"track_id": track_id, "lang": "ru", "provider": "google"})).status_code == 400
    assert (await c.put("/api/lyrics/translation/line", json={"track_id": track_id, "lang": "ru", "index": 9, "text": "x"})).status_code == 404

    # another text for the track: its translation is made again
    version["n"] = 0
    answers["ovh"] = Found("ovh", plain="one\ntwo")
    await c.post("/api/lyrics/choose", json={"track_id": track_id, "source": "ovh"})
    r = (await c.get("/api/lyrics/translation", params={"track_id": track_id, "lang": "ru"})).json()
    assert (r["lines"], r["edited"]) == (["ru:one", "ru:two"], [])

    asked.clear()
    answers["netease"] = Found("netease", lines=[{"t": i * 1000, "text": line}
                                              for i, line in enumerate(["君はつぶやいた", "", "猫の後を", "君はつぶやいた"])])
    variant = (await c.get("/api/lyrics/probe", params={"track_id": track_id, "source": "netease", "refresh": True})).json()
    chosen = (await c.post("/api/lyrics/choose", json={"track_id": track_id, "variant_id": variant["variant_id"]})).json()
    r = (await c.get("/api/lyrics/translation", params={"track_id": track_id, "lang": "ru",
                                                       "variant_id": chosen["variant_id"]})).json()
    assert (r["provider"], r["lines"][2], r["edited"]) == ("llm", "вслед за котом", [2])
    assert not asked
    r = (await c.get("/api/lyrics/translation", params={"track_id": track_id, "lang": "ru"})).json()
    assert r["lines"][2] == "вслед за котом"

    # translator metadata: LLM only
    r = (await c.get("/api/lyrics/translators")).json()
    assert [x["id"] for x in r["providers"]] == ["llm"] and {"code": "en", "title": "English"} in r["langs"]


def test_a_song_may_be_in_several_languages():
    from app.lyrics.translate import languages

    ja = "君はふてぶてしくつぶやいた\n" * 8
    assert languages(ja + "永遠\n") == ["ja"]  # a line of kanji alone is still Japanese
    assert languages(ja + "and I could leave it on a shelf\nyou know that I love you\nit is all for you\n") == ["ja", "en"]
    assert languages(ja + "oh baby\n") == ["ja"]  # a borrowed phrase is not a language of the song
    assert languages("Тёплое место, но улицы ждут\n" * 4) == ["ru"]
    assert languages("la la la\n" * 5) == [] and languages("") == []


async def test_genre_sources_ignore_file_and_block_manual_edits(env):
    from app import tags
    from app.db import session_scope
    from app.models.library import Track

    track_id = await add_track("nd-genres")
    async with session_scope() as s:
        track = await s.get(Track, track_id)
        track.genre = "Jazz"  # legacy/file Track.genre is ignored
        track.genre_sources = {"spotify": ["Pop"], "file": [" pop ", "Rock"]}
        await s.flush()
        await tags.sync(s, [track_id])

    client = env["client"]
    data = (await client.get("/api/tags")).json()
    names = {t["name"]: str(t["id"]) for g in data["groups"] if g["id"] == "genre" for t in g["tags"]}
    assert set(names) == {"Поп"}
    provenance = (await client.get("/api/tags/genre-sources")).json()[str(track_id)]
    assert provenance[names["Поп"]] == ["spotify"]

    # Users cannot remove or add Hub-managed auto tags
    response = await client.post("/api/tags/assign", json={"track_ids": [track_id], "remove": [int(names["Поп"])]})
    assert response.status_code == 403
    async with session_scope() as s:
        track = await s.get(Track, track_id)
        track.genre_sources = {**track.genre_sources, "lastfm": ["pop"]}
        await s.flush()
        await tags.sync(s, [track_id])
    sources = (await client.get("/api/tags/genre-sources")).json()
    assert set(sources[str(track_id)][names["Поп"]]) == {"spotify", "lastfm"}


async def test_tags_languages_genres_and_ones_own(env):
    from app import tags
    from app.db import session_scope
    from app.lyrics.providers import Found
    from app.models.accounts import User
    from app.models.library import Track
    from app.security import encrypt

    c, answers = env["client"], env["answers"]
    a = await add_track("nd1")
    b = await add_track("nd2")
    async with session_scope() as s:
        (await s.get(Track, a)).genre_sources = {"deezer": ["Asian Music"]}
    answers["lrclib"] = Found("lrclib", plain="君はふてぶてしくつぶやいた\n" * 6 + "and you know that I love you\n" * 3)
    await c.get("/api/lyrics", params={"nd_song_id": "nd1"})  # the lyrics are found: the languages are told
    async with session_scope() as s:
        await tags.sync(s)
    r = (await c.get("/api/tags")).json()
    by = {g["id"]: {t["name"]: t for t in g["tags"]} for g in r["groups"]}
    assert set(by["lang"]) == {"Японский", "Английский"}
    assert by["lang"]["Японский"]["emoji"] == "🇯🇵" and by["lang"]["Английский"]["emoji"] == "🇬🇧"
    assert set(by["context"]) == {"Азиатская"} and by["genre"] == {} and by["own"] == {}
    assert sorted((await by_songs(r["map"]))["nd1"]) == sorted([by["lang"]["Японский"]["id"], by["lang"]["Английский"]["id"], by["context"]["Азиатская"]["id"]])
    assert "nd2" not in (await by_songs(r["map"]))

    # a tag of one's own, on several tracks at once; the same name again is the same tag
    chill = (await c.post("/api/tags", json={"name": "  chill "})).json()
    assert chill["group"] == "own" and (await c.post("/api/tags", json={"name": "CHILL"})).json()["id"] == chill["id"]
    r = (await c.post("/api/tags/assign", json={"track_ids": await tids("nd1", "nd2"), "add": [chill["id"]]})).json()
    assert chill["id"] in (await by_songs(r["map"]))["nd1"] and (await by_songs(r["map"]))["nd2"] == [chill["id"]]

    # auto tags cannot be modified by hand; own tags can be removed and are strictly per-user
    en = by["lang"]["Английский"]["id"]
    assert (await c.post("/api/tags/assign", json={"track_ids": await tids("nd1"), "remove": [en]})).status_code == 403
    assert (await c.post("/api/tags/assign", json={"track_ids": await tids("nd1"), "remove": [chill["id"]]})).status_code == 200
    r = (await c.get("/api/tags")).json()
    assert en in (await by_songs(r["map"]))["nd1"] and chill["id"] not in (await by_songs(r["map"]))["nd1"]

    # Another user does not see this user's own tags
    async with session_scope() as s:
        other = User(nd_username="other_listener", nd_password_enc=encrypt("x"))
        s.add(other)
        await s.flush()
        other_cat = await tags.catalog(s, other.id)
        other_own = next(g["tags"] for g in other_cat["groups"] if g["id"] == "own")
        assert other_own == []

    # «no lyrics for this track» is «Без слов», and the languages of the old text are gone
    await c.post("/api/lyrics/choose", json={"track_id": b, "source": None})
    await c.post("/api/lyrics/choose", json={"track_id": a, "source": None})
    r = (await c.get("/api/tags")).json()
    names = {t["id"]: t["name"] for g in r["groups"] for t in g["tags"]}
    assert [names[i] for i in (await by_songs(r["map"]))["nd2"] if names[i] != "chill"] == ["Без слов"]
    assert sorted(names[i] for i in (await by_songs(r["map"]))["nd1"]) == ["Азиатская", "Без слов"]


async def test_no_words_by_source_and_lyrics_choice(env):
    from app import tags
    from app.db import session_scope
    from app.lyrics.providers import Found

    c, answers = env["client"], env["answers"]
    a = await add_track("nd1")
    b = await add_track("nd2")
    async with session_scope() as s:
        await tags.sync(s)

    async def state() -> dict:
        r = (await c.get("/api/tags")).json()
        names = {t["id"]: t["name"] for g in r["groups"] for t in g["tags"]}
        return {song: sorted(names[i] for i in ids) for song, ids in (await by_songs(r["map"])).items()}

    # «no lyrics» chosen in the lyrics sheet sets «Без слов»
    await c.post("/api/lyrics/choose", json={"track_id": a, "source": None})
    assert (await state()) == {"nd1": ["Без слов"]}

    # a source that calls the track an instrumental sets the tag by itself; a text found elsewhere outweighs it
    answers["lrclib"] = Found("lrclib", instrumental=True)
    await c.get("/api/lyrics", params={"nd_song_id": "nd2"})
    assert (await state())["nd2"] == ["Без слов"]
    answers["ovh"] = Found("ovh", plain="and you know that I love you\n" * 6)
    await c.post("/api/lyrics/reset", json={"track_id": b})
    assert (await state())["nd2"] == ["Английский"]


async def test_own_tags_are_renamed_merged_deleted_and_selections_follow(env):
    c = env["client"]
    await add_track("nd1")
    await add_track("nd2")
    chill = (await c.post("/api/tags", json={"name": "chill"})).json()["id"]
    calm = (await c.post("/api/tags", json={"name": "calm"})).json()["id"]
    road = (await c.post("/api/tags", json={"name": "для дороги"})).json()["id"]
    await c.post("/api/tags/assign", json={"track_ids": await tids("nd1"), "add": [chill, road]})
    await c.post("/api/tags/assign", json={"track_ids": await tids("nd2"), "add": [calm]})

    sel = (await c.post("/api/tags/selections", json={"name": " Тихое ", "scope": "liked", "filter": {str(calm): "yes", str(road): "no", "bogus": "yes"}})).json()
    assert (sel["name"], sel["filter"]) == ("Тихое", {str(calm): "yes", str(road): "no"})
    assert (await c.post("/api/tags/selections", json={"name": "x", "scope": "liked", "filter": {}})).status_code == 400
    assert (await c.post("/api/tags/selections", json={"name": "x", "scope": "nowhere", "filter": {"1": "yes"}})).status_code == 422

    assert (await c.put(f"/api/tags/{calm}", json={"name": "CHILL"})).status_code == 409  # that name is taken: merge them
    r = (await c.put(f"/api/tags/{road}", json={"name": "в дорогу"})).json()
    assert "в дорогу" in [t["name"] for g in r["groups"] for t in g["tags"]]

    r = (await c.post(f"/api/tags/{calm}/merge", json={"into": chill})).json()
    assert sorted((await by_songs(r["map"]))["nd1"]) == sorted([chill, road]) and (await by_songs(r["map"]))["nd2"] == [chill]
    assert calm not in [t["id"] for g in r["groups"] for t in g["tags"]]
    assert (await c.get("/api/tags/selections/all")).json()[0]["filter"] == {str(chill): "yes", str(road): "no"}

    r = (await c.delete(f"/api/tags/{road}")).json()
    assert (await by_songs(r["map"]))["nd1"] == [chill] and (await c.get("/api/tags/selections/all")).json()[0]["filter"] == {str(chill): "yes"}
    assert (await c.delete(f"/api/tags/{road}")).status_code == 404

    r = (await c.put(f"/api/tags/selections/{sel['id']}", json={"name": "Спокойное", "scope": "library", "filter": {"untagged": "no"}})).json()
    assert (r["name"], r["scope"], r["filter"]) == ("Спокойное", "library", {"untagged": "no"})
    assert (await c.delete(f"/api/tags/selections/{sel['id']}")).json() == {"ok": True}
    assert (await c.get("/api/tags/selections/all")).json() == []


async def test_the_kind_of_a_text_matters_more_than_its_source(env):
    """A text timed by the word, from a later source, beats one timed by the line from an earlier one; of two of
    a kind the earlier source wins."""
    from app.lyrics.providers import Found

    c, calls, answers = env["client"], env["calls"], env["answers"]
    await add_track()
    answers.update(lrclib=Found("lrclib", lines=[{"t": 0, "text": "по строкам"}]),
                   lrcred=Found("lrcred", lines=[{"t": 0, "text": "тоже по строкам"}]),
                   lyricsplus=Found("lyricsplus", lines=[{"t": 0, "text": "по словам", "words": [{"t": 0, "text": "по "}, {"t": 300, "text": "словам"}]}]),
                   netease=Found("netease", lines=[{"t": 0, "text": "не спросят"}]))
    r = (await c.get("/api/lyrics", params={"nd_song_id": "nd1"})).json()
    assert (r["kind"], r["source"], r["source_title"]) == ("word", "lyricsplus", "LyricsPlus")
    assert calls == ["spicylyrics", "lrcred", "lyricsplus"]  # words in hand: nobody else is asked

    answers.pop("lyricsplus")
    answers.pop("netease")
    r = (await c.post("/api/lyrics/reset", json={"track_id": r["track_id"]})).json()
    assert (r["kind"], r["source"]) == ("synced", "lrcred")  # of two texts timed by the line, the earlier source's


def test_lyricsplus_lines():
    from app.lyrics import parse

    lines = parse.parse_lyricsplus([
        {"time": 2000, "duration": 1500, "text": "second line", "syllabus": [{"time": 2000, "duration": 700, "text": "second "},
                                                                         {"time": 2700, "duration": 800, "text": "line"}]},
        {"time": 0, "duration": 900, "text": "first", "syllabus": [{"time": 0, "duration": 900, "text": "first"}]},
        {"time": 5000, "duration": 10, "text": "  "}, {"text": "no time"}, "junk"])
    assert lines == [
        {"t": 0, "end": 900, "text": "first", "words": [{"t": 0, "end": 900, "text": "first"}]},
        {"t": 2000, "end": 3500, "text": "second line", "words": [{"t": 2000, "end": 2700, "text": "second"}, {"t": 2700, "end": 3500, "text": "line"}]},
    ]
    assert parse.kind_of(lines, None) == "word"


async def test_sources_that_know_a_recording_by_its_isrc():
    from app.lyrics import providers
    from app.lyrics.providers import Query

    q = Query(artist="Queen", title="Bohemian Rhapsody", duration_s=355, isrc="gbum71029604")
    with respx.mock(assert_all_called=False) as mock:
        mock.get("https://lrc.red/s/GBUM71029604.json").mock(return_value=httpx.Response(200, json={
            "duration": 356.5, "files": {"lyricsfile": "https://lrc.red/s/GBUM71029604.lyricsfile.yaml"}}))
        mock.get("https://lrc.red/s/GBUM71029604.lyricsfile.yaml").mock(return_value=httpx.Response(200, text=(
            "lines:\n  - text: Is this the real life?\n    start_ms: 0\n    end_ms: 2906\n    words:\n"
            "      - {text: 'Is ', start_ms: 0, end_ms: 458}\n      - {text: 'this', start_ms: 458, end_ms: 806}\n")))
        found = await providers.from_lrcred(q)
        assert found is not None and found.kind == "word" and found.lines[0]["words"][1] == {"t": 458, "end": 806, "text": "this"}
        # no ISRC: nothing to ask; a record of another length is not this recording
        assert await providers.from_lrcred(Query(artist="Queen", title="Bohemian Rhapsody", duration_s=355)) is None
        assert await providers.from_lrcred(Query(artist="Queen", title="x", duration_s=200, isrc="GBUM71029604")) is None

        route = mock.get(providers.LYRICSPLUS_URL).mock(return_value=httpx.Response(200, json={
            "metadata": {"totalDuration": 356520},
            "lyrics": [{"time": 0, "duration": 2906, "text": "Is this the real life?",
                        "syllabus": [{"time": 0, "duration": 458, "text": "Is "}, {"time": 458, "duration": 348, "text": "this "}]}]}))
        found = await providers.from_lyricsplus(q)
        assert found is not None and (found.source, found.kind) == ("lyricsplus", "word")
        assert dict(route.calls.last.request.url.params) == {"isrc": "GBUM71029604"}
        # by the names it asks with the length, and with none it does not guess
        await providers.from_lyricsplus(Query(artist="Queen", title="Bohemian Rhapsody", duration_s=355))
        assert dict(route.calls.last.request.url.params) == {"title": "Bohemian Rhapsody", "artist": "Queen", "duration": "355"}
        assert await providers.from_lyricsplus(Query(artist="Queen", title="Bohemian Rhapsody")) is None
        mock.get(providers.LYRICSPLUS_URL).mock(return_value=httpx.Response(404, json={"error": {}}))
        assert await providers.from_lyricsplus(q) is None
        mock.get(providers.LYRICSPLUS_URL).mock(return_value=httpx.Response(400, json={"error": "bad"}))
        assert await providers.from_lyricsplus(q) is None
        mock.get(providers.LYRICSPLUS_URL).mock(return_value=httpx.Response(204))
        assert await providers.from_lyricsplus(q) is None
        # primary 500 falls back to secondary mirror (and handles 404 there cleanly)
        mock.get(providers.LYRICSPLUS_URLS[0]).mock(return_value=httpx.Response(500))
        mock.get(providers.LYRICSPLUS_URLS[1]).mock(return_value=httpx.Response(404))
        assert await providers.from_lyricsplus(q) is None


async def test_musixmatch_android_api_and_token_refresh(monkeypatch):
    from app.lyrics import sources_extra
    from app.lyrics.base import Query

    monkeypatch.setattr(sources_extra, "_mxm_anon_token", None)
    monkeypatch.setattr(sources_extra, "_mxm_anon_at", 0.0)
    tokens = iter(["expired_tok", "fresh_tok"])
    with respx.mock(assert_all_called=False) as mock:
        tok_route = mock.get("https://apic.musixmatch.com/ws/1.1/token.get").mock(
            side_effect=lambda _req: httpx.Response(200, json={"message": {"body": {"user_token": next(tokens)}}})
        )

        def macro_reply(req: httpx.Request) -> httpx.Response:
            assert req.url.params.get("app_id") == "android-player-v1.0"
            if req.url.params.get("usertoken") == "expired_tok":
                return httpx.Response(200, json={"message": {"header": {"status_code": 401, "hint": "renew"}, "body": {}}})
            return httpx.Response(200, json={
                "message": {
                    "header": {"status_code": 200},
                    "body": {
                        "macro_calls": {
                            "matcher.track.get": {"message": {"body": {"track": {
                                "track_name": "Bohemian Rhapsody",
                                "artist_name": "Queen",
                                "track_length": 355,
                                "has_richsync": 1,
                                "commontrack_id": 132596578,
                            }}}},
                        }
                    },
                }
            })

        mock.get("https://apic.musixmatch.com/ws/1.1/macro.subtitles.get").mock(side_effect=macro_reply)
        mock.get("https://apic.musixmatch.com/ws/1.1/track.richsync.get").mock(
            return_value=httpx.Response(200, json={
                "message": {
                    "body": {
                        "richsync": {
                            "richsync_body": '[{"ts": 0.02, "te": 2.5, "x": "Is this", "l": [{"c": "Is", "o": 0.0}, {"c": " ", "o": 0.3}, {"c": "this", "o": 0.4}]}]'
                        }
                    }
                }
            })
        )
        found = await sources_extra.from_musixmatch(Query(artist="Queen", title="Bohemian Rhapsody", duration_s=355))
        assert tok_route.call_count == 2
        assert found is not None and found.source == "musixmatch" and found.kind == "word"
        assert found.lines[0]["text"] == "Is this"


async def test_qqmusic_shc_search_and_musicu_lyric_fallback():
    from app.lyrics import sources_extra
    from app.lyrics.base import Query

    with respx.mock(assert_all_called=True) as mock:
        mock.get("https://shc.y.qq.com/soso/fcgi-bin/client_search_cp").mock(return_value=httpx.Response(200, json={
            "data": {"song": {"list": [{"songmid": "0045tAZt4NjeBS", "songname": "Группа крови", "singer": [{"name": "Кино"}], "interval": 284}]}}
        }))
        mock.get("https://c.y.qq.com/lyric/fcgi-bin/fcg_query_lyric_new.fcg").mock(
            return_value=httpx.Response(200, json={"retcode": 1101})
        )
        import base64
        encoded = base64.b64encode("[00:00.00]Группа крови - Кино\n[00:45.52]Тёплое место".encode()).decode()
        mock.post("https://u.y.qq.com/cgi-bin/musicu.fcg").mock(
            return_value=httpx.Response(200, json={"req": {"code": 0, "data": {"lyric": encoded}}})
        )
        found = await sources_extra.from_qqmusic(Query(artist="Кино", title="Группа крови", duration_s=284))
        assert found is not None and found.source == "qqmusic" and found.kind == "synced"
        assert found.lines == [{"t": 45520, "text": "Тёплое место"}]


async def test_spotify_lyrics_prefers_warm_catalog_search_before_session(monkeypatch):
    from types import SimpleNamespace

    from app.catalog.models import CatalogTrack, SearchResults
    from app.lyrics import sources_extra
    from app.lyrics.base import Query

    async def fake_cred() -> str:
        return "secret"

    async def fake_catalog_search(q: str, *, kinds: tuple[str, ...] = ("track",), limit: int = 6) -> SearchResults:
        return SearchResults(tracks=[
            CatalogTrack(ref="sp:4iRg9tHDgmRPvv56IC46Pl", source="sp", id="4iRg9tHDgmRPvv56IC46Pl",
                         title="Группа крови", artist="Кино", artists=["Кино"], duration_s=284)
        ])

    async def fail_session_search(*args, **kwargs):
        raise AssertionError("spotify_session.search_tracks should not be called when catalog search succeeds")

    async def fake_track_lyrics(secret: str, track_id: str) -> dict:
        assert secret == "secret" and track_id == "4iRg9tHDgmRPvv56IC46Pl"
        return {"lyrics": {"syncType": "LINE_SYNCED", "lines": [{"startTimeMs": "1000", "words": "Тёплое место"}]}}

    monkeypatch.setattr(sources_extra, "spotify_credential", fake_cred)
    monkeypatch.setattr(sources_extra.services, "svc", SimpleNamespace(spotify=SimpleNamespace(search=fake_catalog_search)))
    monkeypatch.setattr(sources_extra.spotify_session, "search_tracks", fail_session_search)
    monkeypatch.setattr(sources_extra.spotify_session, "track_lyrics", fake_track_lyrics)

    found = await sources_extra.from_spotify(Query(artist="Кино", title="Группа крови", duration_s=284))
    assert found is not None and found.source == "spotify" and found.kind == "synced"


async def test_karalyr_omits_album_and_validates_same_song():
    from app.lyrics import sources_extra
    from app.lyrics.base import Query

    with respx.mock(assert_all_called=True) as mock:
        route = mock.get("https://karalyr.com/api/get").mock(
            return_value=httpx.Response(
                200,
                json={
                    "artistName": "Ana Kokic",
                    "trackName": "Svejedno",
                    "duration": 197.621,
                    "syncedLyrics": "[00:01.00]<00:01.00>Hello <00:02.00>world",
                },
            )
        )
        found = await sources_extra.from_karalyr(
            Query(artist="Ana Kokic", title="Svejedno", album="Some Edition", duration_s=198)
        )
        assert dict(route.calls.last.request.url.params) == {"artist_name": "Ana Kokic", "track_name": "Svejedno"}
        assert found is not None and found.source == "karalyr" and found.kind == "word"

        mock.get("https://karalyr.com/api/get").mock(
            return_value=httpx.Response(
                200,
                json={
                    "artistName": "Wrong Artist",
                    "trackName": "Other Song",
                    "duration": 120.0,
                    "syncedLyrics": "[00:01.00]Wrong",
                },
            )
        )
        assert await sources_extra.from_karalyr(Query(artist="Ana Kokic", title="Svejedno", duration_s=198)) is None


def test_how_a_text_is_read():
    from app.lyrics import reading

    ja = reading.of(["名前を呼ぶよ", "Hello 世界", ""], "ja")
    assert ja is not None and ja.lines == ["namae wo yobu yo", "Hello sekai", ""]
    assert ja.ruby is not None
    assert ja.ruby[0] == [("名前", "なまえ"), ("を", None), ("呼ぶ", "よぶ"), ("よ", None)] and ja.ruby[2] == []
    assert (zh := reading.of(["月亮代表我的心 forever"], "zh")) is not None and zh.lines == ["yuè liàng dài biǎo wǒ de xīn forever"]
    # Korean: a consonant is carried over to a following vowel; two ㄹ in a row are «ll»
    assert (ko := reading.of(["사랑해요", "한국어를 읽어요", "빨리 달려"], "ko")) is not None and ko.lines == ["saranghaeyo", "hangugeoreul ilgeoyo", "ppalli dallyeo"]
    assert reading.of(["plain english"], "en") is None and reading.of(["", " "], "ja") is None


async def test_a_text_comes_with_its_reading(env):
    from app.lyrics.providers import Found

    c, answers = env["client"], env["answers"]
    await add_track()
    answers["lrclib"] = Found("lrclib", lines=[{"t": 0, "text": "名前を呼ぶよ"}, {"t": 4000, "text": "世界"}])
    r = (await c.get("/api/lyrics", params={"nd_song_id": "nd1"})).json()
    assert r["reading"]["lang"] == "ja" and r["reading"]["lines"] == ["namae wo yobu yo", "sekai"]
    assert r["reading"]["ruby"][1] == [["世界", "せかい"]]
    answers["lrclib"] = Found("lrclib", lines=[{"t": 0, "text": "just english"}])
    r = (await c.post("/api/lyrics/reset", json={"track_id": r["track_id"]})).json()
    assert r["reading"] is None


async def test_a_model_that_miscounts_is_asked_for_the_lines_in_halves(monkeypatch):
    """One stubborn line does not cost the whole song its translation."""
    import json
    from types import SimpleNamespace

    from app.ai import llm as llm_mod
    from app.lyrics import translate

    asked: list[int] = []

    class Completions:
        async def create(self, **kw):
            text = kw["messages"][1]["content"]
            lines = [x.split(". ", 1)[1] for x in text.split("lines:\n", 1)[1].splitlines()]
            asked.append(len(lines))
            out = [f"<{x}>" for x in lines]
            if len(lines) > 2 and "bad" in lines:
                out = out[:-1]  # a line is lost whenever «bad» is among more than two
            return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=json.dumps({"lines": out})))])

    class Client:
        base_url, model = "https://openrouter.ai/api/v1", "m"
        _client = SimpleNamespace(chat=SimpleNamespace(completions=Completions()))

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return None

    monkeypatch.setattr(llm_mod, "LLMClient", Client)
    monkeypatch.setattr(llm_mod, "configured", lambda: True)
    got = await translate.llm(["a", "b", "bad", "d", "e", "f", "g", "h"], "ru")
    assert got == ["<a>", "<b>", "<bad>", "<d>", "<e>", "<f>", "<g>", "<h>"]
    assert asked[:2] == [8, 8] and 2 in asked  # asked twice whole, then in halves down to where it counts right


async def test_a_track_that_only_plays_has_its_text_too(env, monkeypatch):
    """A song of the catalog nobody downloaded (a wave, a friend's pick): asking for its text makes the track of the
    catalog's record, and the text is found and kept as for a downloaded one."""
    from app.catalog import track_records
    from app.catalog.models import CatalogTrack
    from app.lyrics.providers import Found

    c, calls, answers = env["client"], env["calls"], env["answers"]

    async def catalog_track(ref):
        return CatalogTrack(ref=ref, source="dz", id=ref[3:], title="Usseewa", artist="Ado", duration_s=205) if ref == "dz:55" else None

    monkeypatch.setattr(track_records, "catalog_track", catalog_track)
    answers["lrclib"] = Found(source="lrclib", plain="первая строка\nвторая строка")
    r = (await c.get("/api/lyrics", params={"ref": "dz:55"})).json()
    assert r["track_id"] is not None and r["kind"] == "plain" and "вторая строка" in r["plain"]
    asked = len(calls)
    again = (await c.get("/api/lyrics", params={"ref": "dz:55"})).json()
    assert again["track_id"] == r["track_id"] and len(calls) == asked  # kept: the sources are not asked twice
    assert (await c.get("/api/lyrics", params={"ref": "dz:56"})).json()["track_id"] is None


async def test_a_track_joined_away_while_its_tags_are_told_is_left_out_not_an_error(env, monkeypatch):
    """The sync at start reads every track, then writes their tags: a track «Наведение порядка» joined into another
    meanwhile is gone by then — its tags are not written, the others' are."""
    from sqlalchemy import delete, select

    from app import tags
    from app.db import session_scope
    from app.models.library import Track
    from app.models.tags import TrackTag

    gone, kept = await add_track("nd-gone"), await add_track("nd-kept")
    async with session_scope() as s:
        for tid in (gone, kept):
            (await s.get(Track, tid)).genre_sources = {"spotify": ["Rock"]}
    real = tags.get_or_create
    joined = []

    async def get_or_create(s, *args, **kw):  # first call is once the tracks are read: one is joined away now
        joined.append(args)
        if len(joined) == 1:
            async with session_scope() as other:
                await other.execute(delete(Track).where(Track.id == gone))
        return await real(s, *args, **kw)

    monkeypatch.setattr(tags, "get_or_create", get_or_create)
    async with session_scope() as s:
        await tags.sync(s, [gone, kept])
    async with session_scope() as s:
        assert set(await s.scalars(select(TrackTag.track_id))) == {kept}


async def test_the_tags_unchanged_are_not_made_again(env):
    """`/api/tags` asked again with the version it gave: 304; a track's tag changed: another version, the new map."""
    from app import tags
    from app.db import session_scope
    from app.models.library import Track

    track_id = await add_track("nd-tags-version")
    async with session_scope() as s:
        (await s.get(Track, track_id)).genre_sources = {"spotify": ["Shoegaze"]}
        await s.flush()
        await tags.sync(s, [track_id])
    client = env["client"]
    first = await client.get("/api/tags")
    etag = first.headers["etag"]
    assert (await client.get("/api/tags", headers={"If-None-Match": etag})).status_code == 304
    own = (await client.post("/api/tags", json={"name": "Ночной"})).json()["id"]
    await client.post("/api/tags/assign", json={"track_ids": [track_id], "add": [own]})
    again = await client.get("/api/tags", headers={"If-None-Match": etag})
    assert again.status_code == 200 and again.headers["etag"] != etag
    assert own in again.json()["map"][str(track_id)]
    # where a track's genre comes from is asked apart, by its own version: evidence changed, the tags stay unchanged
    sources = await client.get("/api/tags/genre-sources")
    assert (await client.get("/api/tags/genre-sources", headers={"If-None-Match": sources.headers["etag"]})).status_code == 304
    async with session_scope() as s:
        (await s.get(Track, track_id)).genre_sources = {"spotify": ["Shoegaze"], "lastfm": ["Shoegaze"]}
    assert (await client.get("/api/tags", headers={"If-None-Match": again.headers["etag"]})).status_code == 304
    later = await client.get("/api/tags/genre-sources", headers={"If-None-Match": sources.headers["etag"]})
    assert later.status_code == 200 and set(later.json()[str(track_id)].popitem()[1]) == {"spotify", "lastfm"}


def test_instrumental_placeholder_detection():
    from app.lyrics import parse

    assert parse.is_instrumental([{"t": 5000, "text": "纯音乐，请欣赏"}], None)
    assert parse.is_instrumental([{"t": 5000, "text": "此歌曲为没有填词的dj 舞曲请您欣赏"}], None)
    assert parse.is_instrumental([{"t": 0, "text": "[Instrumental]"}], None)
    assert parse.is_instrumental([{"t": 0, "text": "[Текст песни «Smoke Market»]"}, {"t": 1000, "text": "[Инструментал]"}], None)
    assert parse.is_instrumental(None, "♪ Instrumental ♪")
    assert not parse.is_instrumental([{"t": 0, "text": "-"}], None)
    assert not parse.is_instrumental([{"t": 0, "text": "[Instrumental]"}, {"t": 5000, "text": "Real verse"}, {"t": 9000, "text": "Second line"}], None)
    assert not parse.is_instrumental(None, "Instrumental love\nHold me tight")


async def test_netease_instrumental_after_long_credits_and_yrc():
    from app.lyrics.providers import Query, from_netease

    credits_header = '{"t":0,"c":[{"tx":"作词: "},{"tx":"Composer Name Very Long Credit Line"}]}\n[00:00.00]作曲 : Artist\n'
    with respx.mock(assert_all_called=True) as mock:
        mock.get("https://music.163.com/api/search/get").mock(return_value=httpx.Response(200, json={
            "result": {"songs": [{"id": 1, "name": "Track", "artists": [{"name": "Band"}], "duration": 200_000}]}
        }))
        mock.get("https://music.163.com/api/song/lyric/v1").mock(return_value=httpx.Response(200, json={
            "lrc": {"lyric": f"{credits_header}[00:05.00]纯音乐，请欣赏\n"}
        }))
        found = await from_netease(Query("Band", "Track", duration_s=200))
        assert found is not None and found.instrumental and found.kind == "none"

        mock.get("https://music.163.com/api/song/lyric/v1").mock(return_value=httpx.Response(200, json={
            "yrc": {"lyric": "[5000,1000](5000,1000,0)纯音乐，请欣赏"}
        }))
        found_yrc = await from_netease(Query("Band", "Track", duration_s=200))
        assert found_yrc is not None and found_yrc.instrumental and found_yrc.kind == "none"


async def test_instrumental_placeholder_tags_no_words_and_yields_to_real_text(env):
    from app.lyrics.providers import Found

    c, answers = env["client"], env["answers"]
    t1, t2 = await add_track("nd-inst-only"), await add_track("nd-inst-vs-real")
    answers["netease"] = Found("netease", lines=[{"t": 5000, "text": "纯音乐，请欣赏"}])
    r1 = (await c.get("/api/lyrics", params={"nd_song_id": "nd-inst-only"})).json()
    assert (r1["kind"], r1["source"]) == ("none", "instrumental")
    tag_resp = (await c.get("/api/tags")).json()
    names = {t["id"]: t["name"] for g in tag_resp["groups"] for t in g["tags"]}
    assert [names[i] for i in tag_resp["map"].get(str(t1), [])] == ["Без слов"]

    answers["lrclib"] = Found("lrclib", plain="Real lyrics line one\nReal lyrics line two")
    r2 = (await c.get("/api/lyrics", params={"nd_song_id": "nd-inst-vs-real"})).json()
    assert (r2["kind"], r2["source"], r2["plain"]) == ("plain", "lrclib", "Real lyrics line one\nReal lyrics line two")
    assert t2 not in {int(k) for k, v in (await c.get("/api/tags")).json()["map"].items() if any(names.get(i) == "Без слов" for i in v)}
