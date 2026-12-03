"""«Наведение порядка» by itself (`app/tidy/autopilot.py`): what is sure is done where «Доверие» lets it, marked so
and taken back as one look-through; what is asked waits; what is not to be touched is not looked for; the fuse
stops a look-through that would do too much at once."""

from __future__ import annotations

import pytest

from tests.test_flow import env as env  # the fixture
from tests.test_flow import src_mp3 as src_mp3  # its file
from tests.test_tidy import _add, _open, _scan


async def _trust(levels: dict[str, str] | None = None, fuse: int = 10) -> None:
    from app.db import session_scope
    from app.tidy import autopilot

    async with session_scope() as s:
        await autopilot.set_trust(s, autopilot.Trust(levels={**dict.fromkeys(autopilot.AREAS, "auto"), **(levels or {})},
                                                     fuse=fuse))


async def _titles(*ids: int) -> list[str]:
    from app.db import session_scope
    from app.models import Track

    async with session_scope() as s:
        return [(await s.get(Track, i)).title for i in ids]


async def test_what_is_sure_is_done_by_itself_and_taken_back_as_one_look_through(env):
    c = env["client"]
    a = await _add(artist="Jin", title="Kagerou Days (Official Video)")
    b = await _add(artist="Hayd", title="Superhero [Lyrics]")
    await _trust()
    await _scan(auto=True)
    assert await _titles(a, b) == ["Kagerou Days", "Superhero"]
    assert not await _open(c, "names")  # nothing to answer

    o = (await c.get("/api/tidy")).json()
    assert (o["done_week"], [(x["id"], x["count"]) for x in o["done_areas"]], o["total"]) == (2, [("titles", 2)], 0)
    done = (await c.get("/api/tidy/journal")).json()
    assert {(p["auto"], p["decided_by"], p["state"]) for p in done} == {(True, None, "accepted")}
    (run,) = (await c.get("/api/tidy/runs")).json()
    assert (run["done"], run["kinds"]) == (2, {"title": 2})

    r = await c.post(f"/api/tidy/runs/{run['id']}/revert")
    assert r.json() == {"reverted": 2, "failed": 0}
    assert await _titles(a, b) == ["Kagerou Days (Official Video)", "Superhero [Lyrics]"]
    await _scan(auto=True)  # taken back: answered, not done again
    assert await _titles(a, b) == ["Kagerou Days (Official Video)", "Superhero [Lyrics]"]


async def test_an_area_asked_about_waits_and_one_not_to_be_touched_is_not_looked_for(env):
    c = env["client"]
    a = await _add(artist="Jin", title="Kagerou Days (Official Video)")
    await _trust({"titles": "ask"})
    await _scan(auto=True)
    assert await _titles(a) == ["Kagerou Days (Official Video)"]
    assert [p["subject_id"] for p in await _open(c, "names")] == [a]

    t = (await c.get("/api/tidy/trust")).json()
    assert {x["id"]: x["level"] for x in t["areas"]}["titles"] == "ask" and t["can_edit"]
    r = await c.put("/api/tidy/trust", json={"levels": {"titles": "off"}, "fuse": 10})
    assert r.status_code == 200, r.text
    b = await _add(artist="Hayd", title="Superhero [Lyrics]")
    await _scan(auto=True)
    assert b not in [p["subject_id"] for p in await _open(c, "names")]


async def test_the_fuse_stops_a_kind_people_took_back_too_much_of_not_one_that_has_much_to_do(env):
    """However much there is to do, it is done; when people took back enough of what a kind did by itself, its
    sure proposals wait for a person, and the overview says why."""
    c = env["client"]
    ids = [await _add(artist="Jin", title=f"Song {n} (Official Video)") for n in range(4)]
    await _trust(fuse=50)
    await _scan(auto=True)
    assert await _titles(*ids) == [f"Song {n}" for n in range(4)]  # no cap on how much
    assert (await c.get("/api/tidy")).json()["fused"] == []
    done = [p for p in (await c.get("/api/tidy/journal")).json() if p["kind"] == "title"]
    for p in done[:3]:  # three of four taken back: 75 % — past the fuse
        assert (await c.post(f"/api/tidy/proposals/{p['id']}/revert")).status_code == 200
    more = await _add(artist="Jin", title="Song 9 (Official Video)")
    await _scan(auto=True)
    assert await _titles(more) == ["Song 9 (Official Video)"]
    assert (await c.get("/api/tidy")).json()["fused"] == [
        {"kind": "title", "by": "rule", "taken_back": 3, "done": 4, "waiting": 1}]
    assert more in [p["subject_id"] for p in await _open(c, "names")]  # waits for a person


async def test_a_twin_every_clue_of_which_agrees_is_joined_by_itself(env, monkeypatch):
    from app.db import session_scope
    from app.models import Artist
    from tests.test_twins import _library

    x = await _library(monkeypatch)
    await _trust()
    await _scan(auto=True)
    async with session_scope() as s:
        assert (await s.get(Artist, x["other"])).merged_into_id == x["into"]


async def test_two_recordings_perhaps_one_are_asked_to_be_listened_to(env, monkeypatch):
    """A pair alike but not surely the same is never done by itself: a person listens. «Одна» joins them as a double
    is; «Разные» is not asked again."""
    from app.db import session_scope
    from app.library import acoustic
    from app.models import Track

    c = env["client"]
    a = await _add(artist="Хвост", title="Орландина", path="x/a.mp3", codec="flac", bitrate_kbps=900)
    b = await _add(artist="Хвост", title="Орландина", path="x/b.mp3", codec="mp3", bitrate_kbps=320)

    async def pairs():
        return {(a, b): 0.9}

    monkeypatch.setattr(acoustic, "main_file_pairs", pairs)
    await _trust()
    await _scan(auto=True)
    (p,) = [p for p in await _open(c, "versions") if p["kind"] == "listen"]
    assert (p["subject_id"], p["show"]["keep_id"], p["show"]["likeness"], p["sure"]) == (b, a, 90, False)
    assert (await c.post(f"/api/tidy/proposals/{p['id']}/reject")).status_code == 200
    await _scan(auto=True)
    assert not [p for p in await _open(c, "versions") if p["kind"] == "listen"]  # «Разные»: not asked again
    async with session_scope() as s:
        assert await s.get(Track, b) is not None


async def test_one_recording_code_under_two_tracks_is_a_double_without_hearing_them(env, monkeypatch):
    """A single and the album's track under one ISRC: one recording, joined by itself — the sound need not be
    compared."""
    from app.db import session_scope
    from app.library import acoustic
    from app.models import Track

    async def nothing():
        return {}

    monkeypatch.setattr(acoustic, "main_file_pairs", nothing)
    a = await _add(artist="Кино", title="Кукушка", path="x/a.flac", codec="flac", bitrate_kbps=900, isrc="RUA111111111")
    b = await _add(artist="Кино", title="Кукушка (сингл)", path="x/b.mp3", codec="mp3", bitrate_kbps=320, isrc="RUA111111111")
    await _trust()
    await _scan(auto=True)
    async with session_scope() as s:
        assert await s.get(Track, b) is None and await s.get(Track, a) is not None


async def test_the_codes_of_a_copy_are_the_track_s_it_is_joined_with_and_go_back_with_it(env, monkeypatch):
    from sqlalchemy import select

    from app.db import session_scope
    from app.library import acoustic
    from app.models import Track, TrackIsrc

    a = await _add(artist="Кино", title="Кукушка", path="x/a.flac", codec="flac", bitrate_kbps=900, isrc="RUA111111111",
                   nd_song_id="nd-a")
    b = await _add(artist="Кино", title="Кукушка", path="x/b.mp3", codec="mp3", bitrate_kbps=320, isrc="RUA222222222")
    from app.library.importer import library_abs

    for rel in ("x/a.flac", "x/b.mp3"):  # the copy's file waits in the trash folder to be brought back
        library_abs(rel).parent.mkdir(parents=True, exist_ok=True)
        library_abs(rel).write_bytes(b"sound")

    async def same():
        return {(min(a, b), max(a, b)): 0.99}

    monkeypatch.setattr(acoustic, "main_file_pairs", same)
    c = env["client"]
    await _trust()
    await _scan(auto=True)
    (proposal,) = [p for p in await _open(c, "versions") if p["kind"] == "listen"]
    assert not proposal["sure"]
    assert (await c.post(f"/api/tidy/proposals/{proposal['id']}/accept")).status_code == 200
    async with session_scope() as s:
        assert [(r.isrc, r.track_id) for r in (await s.execute(select(TrackIsrc))).scalars()] == [("RUA222222222", a)]
        from app import links

        assert (await links.find(s, isrc="RUA-222-222-222")).id == a  # the copy's code finds the track it is now
    assert (await c.post(f"/api/tidy/proposals/{proposal['id']}/revert")).status_code == 200
    async with session_scope() as s:
        assert not (await s.execute(select(TrackIsrc))).scalars().all()
        back = (await s.execute(select(Track).where(Track.isrc == "RUA222222222"))).scalar_one()
        assert back.id != a


async def test_two_recordings_stay_two_whichever_of_them_would_stay(env):
    """«Разные» of a double is of the two tracks: a better file of the other one does not ask it again."""
    from app.db import session_scope
    from app.library.files import mains
    from app.models import RecordingLikeness, TrackFile

    a = await _add(artist="Кино", title="Кукушка", path="x/a.flac", codec="flac", bitrate_kbps=900)
    b = await _add(artist="Кино", title="Кукушка", path="x/b.mp3", codec="mp3", bitrate_kbps=128)

    async with session_scope() as s:
        files = await mains(s, {a, b})
        left, right = sorted((files[a].id, files[b].id))
        s.add(RecordingLikeness(file_a=left, file_b=right, likeness=0.99))
    c = env["client"]
    await _scan()
    (p,) = [p for p in await _open(c, "versions") if p["kind"] == "double"]
    assert (await c.post(f"/api/tidy/proposals/{p['id']}/reject")).status_code == 200
    async with session_scope() as s:  # the other one is the better file now: the question would be the other way round
        from sqlalchemy import update

        await s.execute(update(TrackFile).where(TrackFile.track_id == b).values(codec="flac", bitrate_kbps=1411))
    await _scan()
    assert not [p for p in await _open(c, "versions") if p["kind"] == "double"]


async def test_the_ai_s_decisions_done_by_itself_are_looked_over_by_a_person(env, monkeypatch):
    """«Проверить выборочно»: what the AI decided and was done by itself is shown to be looked over; «Верно» takes it
    off the list. What a rule did is not shown there."""
    import json

    from app.ai.llm import LLMClient, LLMUsage
    from app.tidy import ai

    async def call_tool(self, *, system, user_content, tool_name, tool_description, parameters, max_tokens):
        items = json.loads(user_content.split("Items:\n", 1)[1])
        return {"items": [{"id": q["id"], "name": "Группа крови", "sure": True, "why": "Транслит"}
                          for q in items if q.get("name") == "Gruppa krovi"]}, LLMUsage(tokens_in=10, tokens_out=5, cost_usd=0.0001)

    monkeypatch.setattr(ai, "available", lambda: True)
    monkeypatch.setattr(LLMClient, "call_tool", call_tool)
    c = env["client"]
    await _add(artist="Кино", title="Gruppa krovi")
    await _add(artist="Jin", title="Kagerou Days (Official Video)")  # a rule's: not looked over
    await _trust()
    await _scan(auto=True)
    assert (await c.get("/api/tidy")).json()["to_check"] == 1
    (p,) = (await c.get("/api/tidy/spot-check")).json()
    assert (p["kind"], p["by"], p["auto"], p["to"]) == ("cyrillic", "ai", True, "Группа крови")
    r = await c.post(f"/api/tidy/proposals/{p['id']}/confirm")
    assert r.status_code == 200 and r.json()["checked_at"]
    assert (await c.get("/api/tidy/spot-check")).json() == []
    assert (await c.get("/api/tidy")).json()["to_check"] == 0


def _fake_ai(monkeypatch, answer):
    """The AI faked: `answer(task_items)` -> the answer items of a call."""
    import json

    from app.ai.llm import LLMClient, LLMUsage
    from app.tidy import ai

    asked: list[dict] = []

    async def call_tool(self, *, system, user_content, tool_name, tool_description, parameters, max_tokens):
        items = json.loads(user_content.split("Items:\n", 1)[1])
        asked.extend(items)
        return {"items": answer(items)}, LLMUsage(tokens_in=10, tokens_out=5, cost_usd=0.0001)

    monkeypatch.setattr(ai, "available", lambda: True)
    monkeypatch.setattr(LLMClient, "call_tool", call_tool)
    return asked


async def _profile(artist_name: str, ref: str, catalog_name: str | None) -> None:
    from sqlalchemy import select

    from app.db import session_scope
    from app.models import Artist, ArtistRef

    async with session_scope() as s:
        a = (await s.execute(select(Artist).where(Artist.name == artist_name))).scalar_one()
        s.add(ArtistRef(ref=ref, artist_id=a.id, page_json={"artist": {"name": catalog_name}} if catalog_name else None))


async def test_an_artist_s_name_in_cyrillic_is_the_catalog_s_by_rule_and_the_ai_s_only_asked(env, monkeypatch):
    """«Valery Meladze» a catalog writes «Валерий Меладзе»: that, by rule, done by itself. «NILETTO» the AI would
    write «НИЛЕТТО», sure of it — a stage name in Latin letters it cannot tell from a transliteration: asked."""
    asked = _fake_ai(monkeypatch, lambda items: [{"id": q["id"], "name": "НИЛЕТТО", "sure": True, "why": "ИИ"}
                                                 for q in items if q.get("type") == "artist" and q["name"] == "NILETTO"])
    c = env["client"]
    await _add(artist="NILETTO", title="Любимка")
    await _add(artist="Valery Meladze", title="Сэра")
    await _profile("Valery Meladze", "ym:1", "Валерий Меладзе")
    await _trust()
    await _scan(auto=True)
    assert {q["name"] for q in asked if q.get("type") == "artist"} == {"NILETTO"}  # the catalog's said: not asked
    (p,) = [p for p in await _open(c, "names") if p["was"] == "NILETTO"]
    assert (p["to"], p["by"], p["sure"]) == ("НИЛЕТТО", "ai", False)
    done = {p["was"]: (p["to"], p["by"]) for p in (await c.get("/api/tidy/journal")).json() if p["auto"]}
    assert done["Valery Meladze"] == ("Валерий Меладзе", "rule")


async def test_the_ai_sure_of_two_a_catalog_has_apart_is_asked_of_a_person(env, monkeypatch):
    """«DRAM» and «Драма» read alike, the AI is sure they are one — but Spotify has them as two profiles: asked."""
    _fake_ai(monkeypatch, lambda items: [{"id": q["id"], "sure": True, "why": "Транслитерация"} for q in items if "a_tracks" in q])
    c = env["client"]
    await _add(artist="DRAM", title="Broccoli")
    for title in ("Песня", "Ещё одна"):
        await _add(artist="Драма", title=title)
    await _profile("DRAM", "sp:dram", None)
    await _profile("Драма", "sp:drama", None)
    await _trust()
    await _scan(auto=True)
    (p,) = [p for p in await _open(c, "artists") if p["by"] == "ai"]
    assert not p["sure"] and p["why"].endswith("Но в каталоге это два разных профиля")


async def test_a_proposal_is_taken_back_through_the_diagnostics(env, monkeypatch):
    from app import config

    c = env["client"]
    a = await _add(artist="Jin", title="Kagerou Days (Official Video)")
    await _trust()
    await _scan(auto=True)
    assert await _titles(a) == ["Kagerou Days"]
    (p,) = (await c.get("/api/tidy/journal")).json()
    monkeypatch.setenv("DIAG_TOKEN", "t")
    config.get_settings.cache_clear()
    r = await c.post(f"/api/diag/tidy/revert/{p['id']}", headers={"Authorization": "Bearer t"})
    assert r.status_code == 200, r.text
    assert await _titles(a) == ["Kagerou Days (Official Video)"]


async def _lyrics(track_id: int, text: str, source: str = "lrclib") -> None:
    from app.db import session_scope
    from app.models import Lyrics

    async with session_scope() as s:
        s.add(Lyrics(track_id=track_id, kind="plain", source=source, plain=text, search_text=text.casefold()))


def _sources(monkeypatch, texts: dict[str, list[str]]) -> None:
    """The other sources of the text of a song (title -> what they have), as `candidates` gives them."""
    from app.lyrics import service as lyrics_
    from app.lyrics.providers import Found

    async def candidates(s, track):
        return [Found(source="netease", plain=x) for x in texts.get(track.title, [])]

    monkeypatch.setattr(lyrics_, "candidates", candidates)


async def test_a_line_about_an_advert_that_is_sung_is_not_taken_out_of_the_song(env, monkeypatch):
    """«И рекламные погаснут огни» looks like an advert; another source of the song has it: sung — not proposed,
    the AI not even asked. A line another source lacks is sent for review. A song no other source has: whatever
    the AI says, nothing is proposed."""
    asked = _fake_ai(monkeypatch, lambda items: [{"id": q["id"], "drop": q["suspects"], "sure": True, "why": "Реклама"}
                                                 for q in items if "suspects" in q])
    c = env["client"]
    sung = await _add(artist="Алла Пугачёва", title="Прости, поверь")
    site = await _add(artist="Кино", title="Кукушка")
    alone = await _add(artist="Никто", title="Неизвестная")
    await _lyrics(sung, "Прости, поверь\nИ рекламные погаснут огни\nИ ночь придёт")
    await _lyrics(site, "Песен ещё ненаписанных сколько\nПодписывайтесь на наш канал\nСкажи, кукушка, пропой")
    await _lyrics(alone, "Строка одна\nСмотри мой TikTok\nСтрока другая")
    _sources(monkeypatch, {"Прости, поверь": ["Прости, поверь\nИ рекламные погаснут огни\nИ ночь придёт"],
                           "Кукушка": ["Песен ещё ненаписанных сколько\nСкажи, кукушка, пропой"]})
    await _trust()
    await _scan(auto=True)
    assert {q["id"] for q in asked if "suspects" in q} == {site, alone}  # the sung line: not asked at all
    done = [p["subject_id"] for p in (await c.get("/api/tidy/journal")).json() if p["kind"] == "lyrics" and p["auto"]]
    assert done == []
    (proposal,) = await _open(c, "lyrics")
    assert proposal["subject_id"] == site and not proposal["sure"]


async def test_lyrics_wait_for_both_sides_of_a_pending_recording_version(env):
    from sqlalchemy import select

    from app.db import session_scope
    from app.models import Lyrics, TidyProposal
    from app.tidy import kinds

    original = await _add(artist="Example", title="Example song")
    alternate = await _add(artist="Example", title="Example song (Demo)")
    for tid in (original, alternate):
        await _lyrics(tid, "First line\nhttps://example.com/song\nSecond line")
    async with session_scope() as s:
        await kinds.offer(s, kind="version", subject_type="track", subject_id=alternate, was={"together": False},
                          to={"of": original, "label": "Demo"}, show={}, by="rule", sure=True, why="Demo")

    await _trust({"versions": "ask"})
    await _scan(auto=True)
    async with session_scope() as s:
        assert not await s.scalar(select(TidyProposal).where(TidyProposal.kind == "lyrics"))
        assert "https://" in (await s.get(Lyrics, original)).plain

    await _trust()
    await _scan(auto=True)
    async with session_scope() as s:
        history = await s.scalars(select(TidyProposal.kind).where(TidyProposal.state == "accepted")
                                  .order_by(TidyProposal.decided_at))
        assert list(history) == ["version", "lyrics", "lyrics"]
        for tid in (original, alternate):
            assert (await s.get(Lyrics, tid)).plain == "First line\nSecond line"


@pytest.mark.parametrize("nightly", [False, True], ids=["on-change", "nightly"])
async def test_title_and_recording_are_resolved_before_lyrics(env, nightly):
    from sqlalchemy import select

    from app.db import session_scope
    from app.lyrics import service
    from app.models import Lyrics, SongTrack, TidyProposal, Track
    from app.tidy import recordings

    original = await _add(artist="The Weeknd", title="Wanderlust")
    remix = await _add(artist="The Weeknd", title="Wanderlust (Pharrell Remix) | Official Video")
    await _lyrics(remix, "First line\nhttps://example.com/song\nSecond line")
    await _trust()
    for _ in range(2):
        if nightly:
            await _scan(auto=True)
        else:
            await recordings.run(track_id=remix)

    async with session_scope() as s:
        assert (await s.get(Track, remix)).title == "Wanderlust (Pharrell Remix)"
        assert (await s.get(SongTrack, remix)).song_id == (await s.get(SongTrack, original)).song_id
        history = list(await s.scalars(select(TidyProposal).where(TidyProposal.subject_id == remix)
                                       .order_by(TidyProposal.decided_at, TidyProposal.id)))
        assert [(p.kind, p.state, p.auto) for p in history] == [
            ("title", "accepted", True), ("version", "accepted", True), ("lyrics", "accepted", True),
        ]
        assert history[-1].was_json["recording"]["title"] == "Wanderlust (Pharrell Remix)"
        version = history[1].to_json["label"]
        assert history[-1].was_json["recording"]["version"] == version
        assert (await service.query_of(s, await s.get_one(Track, remix))).version == version
        assert (await s.get(Lyrics, remix)).plain == "First line\nSecond line"


@pytest.mark.parametrize("nightly", [False, True], ids=["on-change", "nightly"])
async def test_pending_audio_fingerprint_holds_lyrics_in_both_paths(env, nightly):
    from sqlalchemy import select

    from app.db import session_scope
    from app.library.files import main_of
    from app.models import Lyrics, TidyProposal
    from app.tidy import recordings

    track = await _add(artist="Kanaria", title="ENVY BABY", path="envy.mp3", chroma=None)
    await _lyrics(track, "First line\nhttps://example.com/song\nSecond line")
    await _trust()

    async def run():
        if nightly:
            await _scan(auto=True)
        else:
            await recordings.run(track_id=track)

    await run()
    c = env["client"]
    waiting = (await c.get("/api/tidy/waiting")).json()
    assert any(p["id"] == track and "аудиоотпечаток" in p["reason"] for p in waiting)
    async with session_scope() as s:
        assert not await s.scalar(select(TidyProposal.id).where(TidyProposal.kind == "lyrics"))
        (await main_of(s, track)).chroma = b""
    await run()
    async with session_scope() as s:
        assert (await s.get(Lyrics, track)).plain == "First line\nSecond line"


async def test_conflicting_lyric_sources_wait_for_a_listener(env, monkeypatch):
    from app.db import session_scope
    from app.models import Lyrics

    track = await _add(artist="Example", title="Example song")
    await _lyrics(track, "У дверей стоял к*т.")
    _sources(monkeypatch, {"Example song": ["У дверей стоял кот.", "У дверей стоял кит."]})

    await _trust()
    await _scan(auto=True)

    (proposal,) = await _open(env["client"], "lyrics")
    assert proposal["kind"] == "uncensor" and not proposal["sure"]
    assert "Варианты текста расходятся" in proposal["why"]
    async with session_scope() as s:
        assert (await s.get(Lyrics, track)).plain == "У дверей стоял к*т."


async def test_what_a_person_puts_back_to_be_looked_at_is_not_done_by_itself_again(env):
    """Done by itself, then «Вернуть на рассмотрение»: a question of the person's, however sure it was — the next
    look-through does not do it again."""
    c = env["client"]
    a = await _add(artist="Jin", title="Kagerou Days (Official Video)")
    await _trust()
    await _scan(auto=True)
    (p,) = (await c.get("/api/tidy/journal")).json()
    assert (await c.post(f"/api/tidy/proposals/{p['id']}/review")).status_code == 200
    await _scan(auto=True)
    assert await _titles(a) == ["Kagerou Days (Official Video)"]
    (q,) = await _open(c, "names")
    assert (q["id"], q["sure"], q["auto"]) == (p["id"], False, False)


async def test_one_name_is_one_artist_unless_a_catalog_has_two_profiles(env, monkeypatch):
    """«pyrokinesis» of Deezer and Yandex, and «pyrokinesis» of Spotify: the catalogs found them apart — one artist,
    joined by itself. Two «Mirèle» Spotify has as two profiles: perhaps namesakes, asked. What the AI is not sure of
    a Cyrillic name is not asked at all."""
    _fake_ai(monkeypatch, lambda items: [{"id": q["id"], "name": "Пирокинезис", "sure": False, "why": "Неясно"}
                                         for q in items if q.get("type") == "artist"])
    c = env["client"]
    await _add(artist="pyrokinesis", title="Легенда")
    await _add(artist="Mirèle", title="Une")
    await _profile("pyrokinesis", "dz:1", None)
    await _profile("Mirèle", "sp:1", None)
    # the second record of each name: an artist of their own, as a catalog of the other ones found them
    from sqlalchemy import select

    from app.db import session_scope
    from app.models import Artist, ArtistRef, TrackArtist

    for name, ref, title in (("pyrokinesis", "sp:2", "Ода"), ("Mirèle", "sp:3", "Deux")):
        tid = await _add(artist=f"{name} tmp", title=title)
        async with session_scope() as s:
            other = Artist(name=name)
            s.add(other)
            await s.flush()
            s.add(ArtistRef(ref=ref, artist_id=other.id))
            (await s.execute(select(TrackArtist).where(TrackArtist.track_id == tid))).scalar_one().artist_id = other.id
    await _trust()
    await _scan(auto=True)
    done = [p for p in (await c.get("/api/tidy/journal")).json() if p["kind"] == "artist" and p["auto"]]
    assert [p["show"]["name"] for p in done] == ["pyrokinesis"]
    (p,) = [p for p in await _open(c, "artists")]
    assert (p["show"]["name"], p["sure"]) == ("Mirèle", False) and "тёзки" in p["why"]
    assert not [p for p in await _open(c, "names") if p["kind"] == "cyrillic"]


async def test_an_empty_page_of_a_catalog_is_untied_by_itself_and_never_tied_again(env):
    """«почтисчастье» has the real Spotify profile and an empty one its twin brought: the empty one is untied
    (journal, taken back), is no evidence of two profiles, and is not tied to anybody again while it is empty."""
    from sqlalchemy import select

    from app.catalog import profiles
    from app.db import session_scope
    from app.library import artists
    from app.models import Artist, ArtistRef

    c = env["client"]
    await _add(artist="почтисчастье", title="Песня")
    await _profile("почтисчастье", "sp:real", None)
    await _profile("почтисчастье", "sp:empty", None)
    async with session_scope() as s:
        await profiles.record(s, "sp:real", 7)
        await profiles.record(s, "sp:empty", 0)
    await _trust()
    await _scan(auto=True)
    (p,) = [p for p in (await c.get("/api/tidy/journal")).json() if p["kind"] == "profile"]
    assert (p["auto"], p["show"]["ref"]) == (True, "sp:empty")
    async with session_scope() as s:
        a = (await s.execute(select(Artist).where(Artist.name == "почтисчастье"))).scalar_one()
        assert sorted(await artists.profiles(s, a.id)) == ["sp:real"]
        await artists.tie_profile(s, a.id, "sp:empty")  # an empty page is nobody's
        assert await s.get(ArtistRef, "sp:empty") is None
    assert (await c.post(f"/api/tidy/proposals/{p['id']}/revert")).status_code == 200
    async with session_scope() as s:
        assert (await s.get(ArtistRef, "sp:empty")).artist_id == a.id  # taken back: tied again


async def test_a_name_held_by_a_record_of_no_music_takes_that_record_along(env):
    """«Igor Sklyar» (Spotify, a track) is to be «Игорь Скляр» — a name an artist of no music holds (only a Deezer
    record): the record joins him, the name is his; taken back, the two are apart again, each with their name."""
    from sqlalchemy import select

    from app.db import session_scope
    from app.library import artists
    from app.models import Artist, ArtistRef
    from app.tidy import kinds

    c = env["client"]
    await _add(artist="Igor Sklyar", title="Комарово")
    await _profile("Igor Sklyar", "sp:igor", None)
    async with session_scope() as s:
        empty = await artists.who(s, "Игорь Скляр", "dz:igor")  # a catalog's record, no music
        igor = (await s.execute(select(Artist).where(Artist.name == "Igor Sklyar"))).scalar_one()
        await kinds.offer(s, kind="cyrillic", subject_type="artist", subject_id=igor.id, was={"name": "Igor Sklyar"},
                          to={"name": "Игорь Скляр"}, show={"what": "Исполнитель"}, by="rule", sure=True, why="каталог")
        empty_id, igor_id = empty.id, igor.id
    (p,) = [p for p in await _open(c, "names") if p["subject_id"] == igor_id]
    r = await c.post(f"/api/tidy/proposals/{p['id']}/accept")
    assert r.status_code == 200, r.text
    async with session_scope() as s:
        igor = await s.get(Artist, igor_id)
        assert (igor.name, (await s.get(Artist, empty_id)).merged_into_id) == ("Игорь Скляр", igor_id)
        assert (await s.get(ArtistRef, "dz:igor")).artist_id == igor_id
    assert (await c.post(f"/api/tidy/proposals/{p['id']}/revert")).status_code == 200
    async with session_scope() as s:
        assert ((await s.get(Artist, igor_id)).name, (await s.get(Artist, empty_id)).merged_into_id) == ("Igor Sklyar", None)
        assert (await s.get(Artist, empty_id)).name == "Игорь Скляр"


async def test_the_ai_says_a_tail_with_no_word_of_a_version_is_the_version(env, monkeypatch):
    """«Valak Mountain (Night)»: the AI sure it is the version — told, shown grey; taken back, it is the name's."""
    _fake_ai(monkeypatch, lambda items: [{"id": q["id"], "sure": True, "why": "Ночная версия темы"}
                                         for q in items if q.get("tail") == "Night"])
    from app.db import session_scope
    from app.models import Track

    c = env["client"]
    tid = await _add(artist="Xenoblade", title="Valak Mountain (Night)")
    other = await _add(artist="Eurythmics", title="Sweet Dreams (Are Made Of This)")
    await _trust()
    await _scan(auto=True)
    async with session_scope() as s:
        assert ((await s.get(Track, tid)).version, (await s.get(Track, other)).version) == ("Night", None)
    labels = {x["track_id"]: x["label"] for x in (await c.get("/api/library/version-labels")).json()}
    assert labels[tid] == "Night"
    (p,) = [p for p in (await c.get("/api/tidy/journal")).json() if p["kind"] == "vtail"]
    assert (await c.post(f"/api/tidy/proposals/{p['id']}/revert")).status_code == 200
    async with session_scope() as s:
        assert (await s.get(Track, tid)).version is None
