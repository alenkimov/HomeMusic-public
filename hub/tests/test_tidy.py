"""«Наведение порядка»: what the rules and the AI find, accepting it, taking it back, and not asking twice."""

from __future__ import annotations

import pytest

from tests.support import filed_track
from tests.test_flow import drain_jobs
from tests.test_flow import env as env  # the fixture
from tests.test_flow import src_mp3 as src_mp3  # its file

# ---------------------------------------------------------------- the rules alone


@pytest.mark.parametrize(("title", "artist", "no", "clean"), [
    ("Kagerou Days (Official Video)", "Jin", None, "Kagerou Days"),
    ("neko [Lyrics]", "nekotsuki", None, "neko"),
    ("Song | Official Music Video", "X", None, "Song"),
    ("Песня (Премьера клипа 2023)", "X", None, "Песня"),
    ("Jin - Kagerou Days", "Jin", None, "Kagerou Days"),
    ("LSP - Деньги", "ЛСП", None, "Деньги"),  # the artist spelt otherwise, read the same
    ("03. Name", "X", 3, "Name"),
    ("Song (Live Video)", "X", None, None),  # «Live» is the name's
    ("Song - Remix", "X", None, None),
    ("Video Games", "Lana Del Rey", None, None),
    ("7 rings", "Ariana Grande", 7, None),
    ("Song (New)", "X", None, None),
    ("Eight -THE BEST OF 八王子P-", "Hachioji P", None, None),  # its dashes are the name's
    ("CORE-KrnT edit-", "otetsu", None, None),
])
def test_a_name_loses_what_is_not_the_name(title, artist, no, clean):
    from app.tidy import rules

    got = rules.clean_title(title, artist, no)
    assert (got.title if got else None) == clean


def test_a_name_tells_its_version_as_written():
    from app.tidy import rules

    assert rules.version_of("Trampoline (Sped Up)") == rules.Version("Trampoline", "Sped Up")
    assert rules.version_of("Song (slowed + reverb)").label == "Slowed + Reverb"
    assert rules.version_of("Песня (замедленная версия)").label == "Замедленная версия"
    assert rules.version_of("Song (Deluxe)") is None and rules.version_of("Song") is None
    assert rules.song_key("Song (feat. X) [Live]") == rules.song_key("song") == rules.song_key("Song (Deluxe)")


def test_the_lines_of_a_text_that_are_not_the_song():
    from app.tidy import rules

    junk = rules.lyric_junk(["Подписывайтесь: t.me/abc", "Я пою", "Подпишись на канал", "12 Contributors", "подпиши мне"])
    assert [(j.index, j.sure) for j in junk] == [(0, True), (2, False), (3, True)]


def test_the_credits_a_text_opens_or_closes_with_are_not_the_song():
    from app.tidy import rules

    lines = ["Lyrics: milka", "Vocals: nachi", "Arranged by: Shibayan", "", "ざわめく風", "Music: a sung line",
             "わたしの目", "作曲：Shibayan", "Lyrics & Music: X"]
    assert [j.index for j in rules.lyric_junk(lines) if j.sure] == [0, 1, 2, 7, 8]


# ---------------------------------------------------------------- the library


async def _add(**fields) -> int:
    from app.db import session_scope
    from app.library import artists

    async with session_scope() as s:
        t = filed_track(**{"fingerprint": "x", "chroma": b"", **fields})
        s.add(t)
        await s.flush()
        await artists.credit_track(s, t)
        return t.id


async def _scan(*, auto: bool = False):
    """A look-through. Not `auto`: every area asked about («Доверие»), so what it finds waits to be answered."""
    from app.db import session_scope
    from app.tidy import areas, autopilot, scan

    if not auto:
        async with session_scope() as s:
            await autopilot.set_trust(s, autopilot.Trust(levels=dict.fromkeys(areas.AREAS, "ask")))
    result = await scan.run()
    await _read_lyric_sources()
    return result


async def _read_lyric_sources() -> None:
    """The texts a look-through queued to be read against their other sources, read now, without the pauses."""
    from sqlalchemy import select

    from app.db import session_scope
    from app.jobs import queue
    from app.models.system import Job
    from app.tidy import lyric_requests, lyric_sources

    pause, lyric_sources.PAUSE_S = lyric_sources.PAUSE_S, 0
    try:
        while True:
            async with session_scope() as s:
                job = await s.scalar(select(Job).where(Job.kind == lyric_requests.JOB, Job.status == "queued").limit(1))
                if job is None:
                    return
                job.status = "running"
            await lyric_sources.read(job)
            await queue._finish(job.id, ok=True)
    finally:
        lyric_sources.PAUSE_S = pause


async def _open(c, section: str) -> list[dict]:
    """The open questions of a section (`TidyProposal.section`: names, versions…), or of a tab of the page."""
    from app.tidy import kind_common

    r = await c.get("/api/tidy/proposals", params={"tab": section} if section in kind_common.TABS else {})
    assert r.status_code == 200, r.text
    return [p for p in r.json() if section in kind_common.TABS or p["section"] == section]


async def test_a_name_is_put_right_written_down_and_taken_back(env):
    from app.db import session_scope
    from app.models.library import LibraryEvent, Track

    c = env["client"]
    tid = await _add(artist="Jin", title="Kagerou Days (Official Video)")
    await _add(artist="Jin", title="Kagerou Days", renamed_at=None)
    status = await _scan()
    assert status["ai"] == "off"
    ov = (await c.get("/api/tidy")).json()
    tracks = next(x for x in ov["sections"] if x["id"] == "tracks")  # a track's name: the tracks' tab, its names
    assert [(f["id"], f["count"], f["sure"]) for f in tracks["fixes"]] == [("names", 1, 1)] and ov["checked_at"]

    (p,) = await _open(c, "names")
    assert (p["was"], p["to"], p["by"], p["sure"], p["subject_id"]) == ("Kagerou Days (Official Video)", "Kagerou Days", "rule", True, tid)
    r = await c.post(f"/api/tidy/proposals/{p['id']}/accept")
    assert r.status_code == 200 and r.json()["state"] == "accepted", r.text
    async with session_scope() as s:
        t = await s.get(Track, tid)
        assert t.title == "Kagerou Days" and t.renamed_at is not None
        assert (await s.execute(LibraryEvent.__table__.select().where(
            LibraryEvent.entity_type == "track", LibraryEvent.entity_id == tid
        ))).first() is not None
    (j,) = (await c.get("/api/tidy/journal")).json()
    assert j["id"] == p["id"] and j["decided_by"] == "admin"

    r = await c.post(f"/api/tidy/proposals/{p['id']}/revert")
    assert r.status_code == 200 and r.json()["state"] == "reverted", r.text
    async with session_scope() as s:
        assert (await s.get(Track, tid)).title == "Kagerou Days (Official Video)"
    # taken back is answered: not offered again; a name put by hand is not offered at all
    await _scan()
    assert await _open(c, "names") == []


async def test_a_proposal_of_a_name_changed_since_is_gone(env):
    from app.db import session_scope
    from app.models.library import Track

    c = env["client"]
    tid = await _add(artist="X", title="Song (HD)")
    await _scan()
    (p,) = await _open(c, "names")
    async with session_scope() as s:
        (await s.get(Track, tid)).title = "Другое"
    r = await c.post(f"/api/tidy/proposals/{p['id']}/accept")
    assert r.status_code == 409
    assert await _open(c, "names") == []


async def test_rejecting_and_taking_the_rejection_back(env):
    c = env["client"]
    await _add(artist="X", title="Song (HD)")
    await _scan()
    (p,) = await _open(c, "names")
    assert (await c.post(f"/api/tidy/proposals/{p['id']}/reject")).json()["state"] == "rejected"
    await _scan()
    assert await _open(c, "names") == []  # not asked again
    assert (await c.post(f"/api/tidy/proposals/{p['id']}/reopen")).json()["state"] == "open"
    assert [x["id"] for x in await _open(c, "names")] == [p["id"]]


async def test_a_decision_is_put_back_for_review(env):
    from app.db import session_scope
    from app.models.library import Track

    c = env["client"]
    tid = await _add(artist="X", title="Song (HD)")
    await _add(artist="X", title="Other (Lyrics)")
    await _scan()
    a, b = await _open(c, "names")
    assert (await c.post(f"/api/tidy/proposals/{a['id']}/accept")).status_code == 200
    assert (await c.post(f"/api/tidy/proposals/{b['id']}/reject")).status_code == 200
    assert {x["id"]: x["state"] for x in (await c.get("/api/tidy/journal")).json()} == {a["id"]: "accepted", b["id"]: "rejected"}

    # accepted: undone, and a question again
    r = await c.post(f"/api/tidy/proposals/{a['id']}/review")
    assert r.status_code == 200 and r.json()["state"] == "open", r.text
    async with session_scope() as s:
        assert (await s.get(Track, a["subject_id"])).title == a["was"]
    # rejected: a question again
    assert (await c.post(f"/api/tidy/proposals/{b['id']}/review")).json()["state"] == "open"
    assert {x["id"] for x in await _open(c, "names")} == {a["id"], b["id"]}
    assert (await c.get("/api/tidy/journal")).json() == []
    assert (await c.post(f"/api/tidy/proposals/{a['id']}/review")).status_code == 409  # open already
    assert tid in (a["subject_id"], b["subject_id"])


async def test_artists_that_read_the_same_are_joined_and_parted_again(env):
    from sqlalchemy import select

    from app.db import session_scope
    from app.library import artists
    from app.models.artists import Artist, TrackArtist
    from app.models.library import Track

    c = env["client"]
    async with session_scope() as s:  # two records of one artist, as two catalogs would have them
        lsp = Artist(name="LSP")
        ru = Artist(name="ЛСП")
        s.add_all([lsp, ru])
        await s.flush()
        ids = []
        for who, title in ((lsp, "Coca-Colla"), (ru, "Деньги"), (ru, "Монетка")):
            t = filed_track(artist=who.name, title=title, fingerprint="x")
            s.add(t)
            await s.flush()
            await artists.credit_track(s, t, [who])
            ids.append(t.id)
        lsp_id, ru_id = lsp.id, ru.id
    await _scan()
    (p,) = await _open(c, "artists")
    assert (p["subject_id"], p["was"], p["to"], p["sure"]) == (lsp_id, "LSP", "ЛСП", True)
    # the pages mark it on both artists: who joins and who is joined
    (m,) = (await c.get("/api/tidy/marks")).json()
    assert (m["id"], m["show"]["artist_id"], m["show"]["into_id"]) == (p["id"], lsp_id, ru_id)
    assert (await c.post(f"/api/tidy/proposals/{p['id']}/accept")).status_code == 200
    await drain_jobs()
    async with session_scope() as s:
        assert (await s.get(Artist, lsp_id)).merged_into_id == ru_id
        assert (await s.get(Track, ids[0])).artist == "ЛСП"
    r = await c.post(f"/api/tidy/proposals/{p['id']}/revert")
    assert r.status_code == 200, r.text
    await drain_jobs()
    async with session_scope() as s:
        assert (await s.get(Artist, lsp_id)).merged_into_id is None
        assert (await s.get(Track, ids[0])).artist == "LSP"
        assert (await s.execute(select(TrackArtist.artist_id).where(TrackArtist.track_id == ids[0]))).scalar_one() == lsp_id


async def test_a_version_is_joined_to_its_song_and_parted_again(env):
    from app.db import session_scope
    from app.library import versions
    from app.models.library import Track

    c = env["client"]
    plain = await _add(artist="SHAED", title="Trampoline")
    fast = await _add(artist="SHAED", title="Trampoline (Sped Up)")
    await _add(artist="Other", title="Trampoline (Live)")  # another artist's: not this song
    await _scan()
    (p,) = await _open(c, "versions")
    assert (p["subject_id"], p["to"]) == (fast, "Версия «Sped Up» трека «Trampoline»")
    assert (await c.post(f"/api/tidy/proposals/{p['id']}/accept")).status_code == 200
    async with session_scope() as s:
        card = await versions.card(s, await s.get(Track, plain))
        assert [(v["track_id"], v["label"]) for v in card["versions"]] == [(plain, versions._guess("Trampoline")), (fast, "Sped Up")]
    assert (await c.post(f"/api/tidy/proposals/{p['id']}/revert")).status_code == 200
    async with session_scope() as s:
        assert (await versions.card(s, await s.get(Track, plain)))["song_id"] is None


@pytest.mark.parametrize(("copy_has_file", "own_group"), [(True, False), (True, True), (False, False)])
async def test_version_answer_can_merge_as_duplicate_and_be_reopened(env, copy_has_file, own_group):
    from app.db import session_scope
    from app.library import artists, versions
    from app.library.files import mains
    from app.library.layout import library_abs
    from app.models.library import Song, SongTrack, Track

    c = env["client"]
    original = await _add(artist="X", title="Song", path="orig.mp3", codec="mp3", bitrate_kbps=128)
    live = await _add(artist="X", title="Song (Live)")
    other_version = await _add(artist="X", title="Another release") if own_group else None
    library_abs("orig.mp3").write_bytes(b"original")
    async with session_scope() as s:
        copy = (filed_track(path="copy.flac", codec="flac", bitrate_kbps=900, artist="X", title="Song (Remix)", fingerprint="x")
                if copy_has_file else Track(artist="X", title="Song (Remix)", fingerprint="x", explicit=True))
        if copy_has_file:
            library_abs("copy.flac").write_bytes(b"copy")
        s.add(copy)
        await s.flush()
        await artists.credit_track(s, copy)
        await versions.link(s, None, await s.get(Track, original), await s.get(Track, live))
        other = copy.id
        song_id = (await s.get(SongTrack, original)).song_id
        if own_group:
            await versions.link(s, None, copy, await s.get(Track, other_version))
        kept_song = (await s.get(SongTrack, other)).song_id if own_group else song_id

    await _scan()
    (p,) = await _open(c, "versions")
    assert (p["subject_id"], p["show"]["of_id"]) == (other, original)
    url = f"/api/tidy/proposals/{p['id']}"
    keep, gone = (other, original) if copy_has_file else (original, other)
    r = await c.post(f"{url}/duplicate")
    assert r.status_code == 200, r.text
    assert (r.json()["state"], r.json()["show"]["answer"], r.json()["show"]["keep_id"]) == ("accepted", "duplicate", keep)
    async with session_scope() as s:
        assert await s.get(Track, gone) is None
        assert (await s.get(Song, kept_song)).preferred_track_id == keep
        assert (await s.get(SongTrack, keep)).song_id == (await s.get(SongTrack, live)).song_id
        if own_group:
            assert await s.get(Song, song_id) is None
            assert (await s.get(SongTrack, other_version)).song_id == kept_song
        assert (await mains(s, [keep]))[keep].path == ("copy.flac" if copy_has_file else "orig.mp3")
    r = await c.post(f"{url}/review")
    assert r.status_code == 200, r.text
    assert r.json()["state"] == "open"
    async with session_scope() as s:
        assert await s.get(Track, gone) is not None
        assert (await s.get(Song, song_id)).preferred_track_id == original
        assert (await s.get(SongTrack, original)).song_id == song_id
        if own_group:
            assert (await s.get(SongTrack, other)).song_id == (await s.get(SongTrack, other_version)).song_id == kept_song
        else:
            assert await s.get(SongTrack, other) is None
        assert set(await mains(s, [original, other])) == ({original, other} if copy_has_file else {original})


async def test_different_songs_answer_is_remembered_across_version_offers(env):
    from app.db import session_scope
    from app.models.library import Track, TrackApart
    from app.tidy import scan_versions

    c = env["client"]
    original = await _add(artist="X", title="Song")
    other = await _add(artist="X", title="Song (Remix)")
    await _scan()
    (p,) = await _open(c, "versions")
    r = await c.post(f"/api/tidy/proposals/{p['id']}/reject")
    assert r.status_code == 200, r.text
    assert (r.json()["state"], r.json()["show"]["answer"]) == ("rejected", "different_song")
    async with session_scope() as s:
        assert await s.get(TrackApart, (original, other)) is not None
        # A new label would produce a new proposal key for the same pair.
        (await s.get(Track, other)).title = "Song (Live)"
        await s.flush()
        assert await scan_versions.find_versions(s, None) == 0
    r = await c.post(f"/api/tidy/proposals/{p['id']}/reopen")
    assert r.status_code == 200, r.text
    async with session_scope() as s:
        assert await s.get(TrackApart, (original, other)) is None
    r = await c.post(f"/api/tidy/proposals/{p['id']}/accept")
    assert r.status_code == 200, r.text
    assert r.json()["show"]["label"] == "Live"


async def test_two_copies_become_one_track_and_part_again(env):
    """A copy (told by the sound) joined with the better one: all of it that is the listener's is the kept track's, its
    file goes to the trash folder as a file of the kept one. Taken back, the copy is again, as it was."""
    from sqlalchemy import select

    from app import playlists
    from app.db import session_scope
    from app.library.layout import library_abs
    from app.models.accounts import User
    from app.models.base import utcnow
    from app.models.library import Track
    from app.models.playlists import PlaylistItem

    c = env["client"]
    good = await _add(artist="X", title="Song", path="x/good.flac", codec="flac", bitrate_kbps=900)
    bad = await _add(artist="X", title="Song", path="x/bad.mp3", codec="mp3", bitrate_kbps=128)
    for p in ("x/good.flac", "x/bad.mp3"):
        library_abs(p).parent.mkdir(parents=True, exist_ok=True)
        library_abs(p).write_bytes(b"sound")

    from app.library.files import mains
    from app.models.library import RecordingLikeness

    async with session_scope() as s:
        files = await mains(s, {good, bad})
        a, b = sorted((files[good].id, files[bad].id))
        s.add(RecordingLikeness(file_a=a, file_b=b, likeness=0.99))
    from app.library import tracks
    from app.models.library import TrackCatalogRef
    from app.models.plays import PlayEvent

    other = await _add(artist="Y", title="Другая")
    async with session_scope() as s:
        admin = (await s.execute(select(User))).scalars().first()
        (await s.get(Track, bad)).ref = "dz:777"  # the copy is the song as Deezer has it
        mine = await playlists.create(s, admin.id, "Моё")  # the copy alone
        await playlists.add(s, mine, [bad])
        both = await playlists.create(s, admin.id, "Оба")  # the copy above the one that stays
        await playlists.add(s, both, [bad, other, good])
        mine_id, both_id = mine.id, both.id
        s.add(PlayEvent(user_id=admin.id, event_id="e1", ts=utcnow(), kind="finish", track_id=bad, client="pwa",
                        received_at=utcnow()))

    async def places(pid):
        async with session_scope() as s:
            return list((await s.execute(select(PlaylistItem.track_id).where(PlaylistItem.playlist_id == pid)
                                         .order_by(PlaylistItem.position, PlaylistItem.id))).scalars())

    await _scan()
    (p,) = await _open(c, "versions")
    assert (p["kind"], p["subject_id"], p["sure"], p["was"], p["to"]) == ("double", bad, True, "MP3 · 128 kbps · без альбома", "FLAC · 900 kbps · без альбома")
    assert p["show"]["moves"] == {"liked": False, "playlists": 2, "plays": 1}  # what goes to the one that stays
    assert (await c.post(f"/api/tidy/proposals/{p['id']}/accept")).status_code == 200
    got = (await c.get(f"/api/library/tracks/{good}/files")).json()
    assert [f["codec"] for f in got["files"]] == ["flac"]
    gone = got["events"][0]  # the copy's file: in the trash folder, as a file of the track that stays
    assert (gone["kind"], gone["why"], gone["can_restore"], gone["file"]["codec"]) == ("trashed", "double", True, "mp3")
    assert not library_abs("x/bad.mp3").exists()
    assert await places(mine_id) == [good]
    assert await places(both_id) == [good, other]  # once, at the copy's earlier place
    async with session_scope() as s:
        assert await s.get(Track, bad) is None
        assert (await s.execute(select(PlayEvent.track_id).where(PlayEvent.event_id == "e1"))).scalar_one() == good
        assert (await tracks.by_ref(s, "dz:777")).id == good  # a like of Deezer's record finds the library's track
    r = await c.post(f"/api/tidy/proposals/{p['id']}/revert")
    assert r.status_code == 200, r.text
    async with session_scope() as s:
        back = (await s.execute(select(Track).where(Track.title == "Song", Track.id != good))).scalar_one()
        assert (await s.execute(select(PlayEvent.track_id).where(PlayEvent.event_id == "e1"))).scalar_one() == back.id
        assert (await tracks.by_ref(s, "dz:777")).id == back.id
        assert (await s.execute(select(TrackCatalogRef).where(TrackCatalogRef.track_id == good,
                                                              TrackCatalogRef.ref == "dz:777"))).first() is None
    assert await places(mine_id) == [back.id]
    assert await places(both_id) == [back.id, other, good]  # as it was
    assert library_abs("x/bad.mp3").is_file()
    assert [f["codec"] for f in (await c.get(f"/api/library/tracks/{back.id}/files")).json()["files"]] == ["mp3"]

    # joined again, and its file brought back to the kept one from its journal: there is no copy to part any more
    assert (await c.post(f"/api/tidy/proposals/{p['id']}/review")).status_code == 200
    (p,) = await _open(c, "versions")
    assert (await c.post(f"/api/tidy/proposals/{p['id']}/accept")).status_code == 200
    gone = (await c.get(f"/api/library/tracks/{good}/files")).json()["events"][0]
    assert (await c.post(f"/api/library/tracks/{good}/files/restore/{gone['id']}")).status_code == 200
    r = await c.post(f"/api/tidy/proposals/{p['id']}/revert")
    assert r.status_code == 409 and "вернули" in r.json()["detail"]


async def test_the_lines_of_a_text_that_are_not_the_song_are_dropped_and_come_back(env):
    from app.db import session_scope
    from app.models.lyrics import Lyrics

    c = env["client"]
    tid = await _add(artist="Hayd", title="Superhero")
    text = "Подписывайтесь: t.me/abc\nI am a hero\nhttps://vk.com/x"
    async with session_scope() as s:
        s.add(Lyrics(track_id=tid, kind="plain", source="lrclib", plain=text, search_text=text.casefold()))
    await _scan()
    (p,) = await _open(c, "lyrics")
    assert (p["to"], p["show"]["lines"]) == ("Убрать 2 строки", ["Подписывайтесь: t.me/abc", "https://vk.com/x"])
    assert p["show"]["drop_at"] == [0, 2]  # the places the text's mark finds them by
    assert [m["id"] for m in (await c.get("/api/tidy/marks")).json()] == [p["id"]]
    assert (await c.post("/api/tidy/accept-sure", json={"tab": "lyrics"})).json() == {"accepted": 1, "failed": 0}
    async with session_scope() as s:
        row = await s.get(Lyrics, tid)
        assert (row.plain, row.pinned) == ("I am a hero", True)
    assert (await c.post(f"/api/tidy/proposals/{p['id']}/revert")).status_code == 200
    async with session_scope() as s:
        row = await s.get(Lyrics, tid)
        assert (row.plain, row.pinned) == (text, False)


async def test_the_ai_names_a_russian_artist_in_cyrillic_once_and_is_paid_out_of_the_month(env, monkeypatch):
    from sqlalchemy import select

    from app.ai.llm import LLMClient, LLMUsage
    from app.db import session_scope
    from app.models.accounts import AiUsage
    from app.models.artists import Artist, ArtistName
    from app.tidy import ai

    c = env["client"]
    await _add(artist="Mikhail Krug", title="Vladimirskiy central")
    asked: list[dict] = []

    async def call_tool(self, *, system, user_content, tool_name, tool_description, parameters, max_tokens):
        import json

        items = json.loads(user_content.split("Items:\n", 1)[1])
        asked.extend(items)
        out = []
        for q in items:
            if q.get("type") == "artist" and q["name"] == "Mikhail Krug":
                out.append({"id": q["id"], "name": "Михаил Круг", "sure": True, "why": "Транслит"})
            if q.get("type") == "track":
                out.append({"id": q["id"], "name": "Владимирский централ", "sure": True})
        return {"items": out}, LLMUsage(tokens_in=100, tokens_out=10, cost_usd=0.01)

    monkeypatch.setattr(ai, "available", lambda: True)
    monkeypatch.setattr(LLMClient, "call_tool", call_tool)
    status = await _scan()
    assert status["ai"] == "ok"
    props = await _open(c, "names")
    assert sorted((p["subject_type"], p["was"], p["to"], p["by"]) for p in props) == [
        ("artist", "Mikhail Krug", "Михаил Круг", "ai"), ("track", "Vladimirskiy central", "Владимирский централ", "ai")]
    async with session_scope() as s:
        spent = list((await s.execute(select(AiUsage))).scalars())
        assert [(u.user_id, u.kind) for u in spent] == [(None, "tidy"), (None, "tidy")]
    # the same questions are not paid for again
    n = len(asked)
    await _scan()
    assert len(asked) == n

    artist = next(p for p in props if p["subject_type"] == "artist")
    assert (await c.post(f"/api/tidy/proposals/{artist['id']}/accept")).status_code == 200
    await drain_jobs()
    async with session_scope() as s:
        a = await s.get(Artist, artist["subject_id"])
        names = set((await s.execute(select(ArtistName.name).where(ArtistName.artist_id == a.id))).scalars())
        assert a.name == "Михаил Круг" and {"Mikhail Krug", "Михаил Круг"} <= names  # the Latin is still found
    assert (await c.post(f"/api/tidy/proposals/{artist['id']}/revert")).status_code == 200
    async with session_scope() as s:
        a = await s.get(Artist, artist["subject_id"])
        names = set((await s.execute(select(ArtistName.name).where(ArtistName.artist_id == a.id))).scalars())
        assert a.name == "Mikhail Krug" and "Михаил Круг" not in names


async def test_a_name_put_right_here_may_be_put_right_further(env, monkeypatch):
    from app.ai.llm import LLMClient, LLMUsage
    from app.tidy import ai

    c = env["client"]
    await _add(artist="Михаил Круг", title="Vladimirskiy central (Official Video)")
    await _scan()
    (p,) = await _open(c, "names")
    assert (await c.post(f"/api/tidy/proposals/{p['id']}/accept")).status_code == 200

    async def call_tool(self, *, user_content, **kw):
        import json

        items = json.loads(user_content.split("Items:\n", 1)[1])
        return {"items": [{"id": q["id"], "name": "Владимирский централ", "sure": True}
                          for q in items if q["name"] == "Vladimirskiy central"]}, LLMUsage()

    monkeypatch.setattr(ai, "available", lambda: True)
    monkeypatch.setattr(LLMClient, "call_tool", call_tool)
    await _scan()
    (p,) = await _open(c, "names")
    assert (p["was"], p["to"]) == ("Vladimirskiy central", "Владимирский централ")


async def test_no_ai_past_the_months_allowance(env, monkeypatch):
    from app.ai.llm import LLMClient
    from app.db import session_scope
    from app.models.accounts import AiUsage
    from app.tidy import ai

    await _add(artist="Mikhail Krug", title="Vladimirskiy central")
    async with session_scope() as s:
        s.add(AiUsage(user_id=None, kind="tidy", cost_usd=5.0))

    async def call_tool(self, **kw):
        raise AssertionError("not to be asked")

    monkeypatch.setattr(ai, "available", lambda: True)
    monkeypatch.setattr(LLMClient, "call_tool", call_tool)
    assert (await _scan())["ai"] == "limit"
    ov = (await env["client"].get("/api/tidy")).json()
    assert ov["ai"]["spent_usd"] == 5.0


async def test_only_an_admin_starts_a_look_through(env):
    from app.db import session_scope
    from app.models.system import Job

    c = env["client"]
    r = await c.post("/api/tidy/scan")
    assert r.status_code == 200 and r.json()["running"] is True
    await c.post("/api/tidy/scan")  # one at a time
    async with session_scope() as s:
        from sqlalchemy import func, select

        assert await s.scalar(select(func.count(Job.id)).where(Job.kind == "tidy_scan")) == 1
    await drain_jobs()
    assert (await c.get("/api/tidy")).json()["running"] is False


# ---------------------------------------------------------------- censorship in lyrics


def test_a_censored_word_and_what_may_hide_behind_it():
    from app.tidy import rules

    assert rules.masks("Я б***ь не знаю, «х*й»!") == ["б***ь", "х*й"]
    assert rules.masks("Всё [цензура] надоело") == ["[цензура]"]
    assert rules.masks("строка со * звездой") == []
    # a star not hiding anything: a separator, a name, an action
    assert rules.masks("toushindai no ura•omote") == rules.masks("くって*ねて*あそべ！") == []
    assert rules.masks("ネバーランド - DECO*27") == rules.masks("*sigh* okay") == []
    assert rules.masks("I'm ****ing 'em both, (beep)") == ["****ing", "(beep)"]
    # a bare «beep» is a word of the song
    assert rules.masks("I got a beep from Kim") == rules.masks("They always beep me on a payday") == []
    assert (rules.fits("б***ь", "блять"), rules.fits("б**", "блять"), rules.fits("б***ь", "блин"), rules.fits("х*й", "хуй")) == (
        "strict", "loose", None, "strict")
    assert rules.fits("б***ь", "б***ь") is None
    got = rules.unmask("Я б***ь не знаю, х*й", ["Совсем другое", "Я блять не знаю, хуй"])
    assert got == rules.Unmasked(("блять", "хуй"), True)
    assert rules.unmask("Я б***ь не знаю", ["Мы блять не знаем"]) is None  # another line, not this one whole
    assert rules.put_words("«Б***ь», — сказал", ["блять"]) == "«Блять», — сказал"
    assert rules.put_words("a big ****\xa0boy", ["dick"]) == "a big dick\xa0boy"  # the spaces as they were
    assert rules.put_words("just do that (Beep)", ["what"]) == "just do that (what)"


def test_a_mask_one_censored_word_alone_fits_tells_it():
    from app.tidy import profanity

    assert [profanity.only_fit(m) for m in ("f*ck", "mother****er", "****ing", "с*ка", "по*уй", "B***h")] == [
        "fuck", "motherfucker", "fucking", "сука", "похуй", "bitch"]
    assert profanity.only_fit("s**t") is None and profanity.fits_of("s**t") == ("shit", "slut")  # the line decides
    assert profanity.only_fit("пиз**") is None and "пизде" in profanity.fits_of("пиз**")
    assert profanity.only_fit("****") is None and profanity.only_fit("(beep)") is None  # no letter shown
    assert profanity.known("nigga's") and profanity.known("Bitches") and not profanity.known("True's")


async def _censored(tid: int, timed: bool) -> str:
    from app.db import session_scope
    from app.models.lyrics import Lyrics

    lines = ["Я б***ь не знаю", "что делать"]
    async with session_scope() as s:
        if timed:
            s.add(Lyrics(track_id=tid, kind="word", source="lrclib", lines_json=[
                {"t": 0, "text": lines[0], "words": [{"t": 0, "text": "Я "}, {"t": 300, "text": "б***ь "},
                                                     {"t": 600, "text": "не "}, {"t": 800, "text": "знаю"}]},
                {"t": 2000, "text": lines[1]}], search_text="\n".join(lines).casefold()))
        else:
            s.add(Lyrics(track_id=tid, kind="plain", source="lrclib", plain="\n".join(lines),
                         search_text="\n".join(lines).casefold()))
    return "\n".join(lines)


async def test_a_censored_word_comes_back_from_another_source_with_its_timing(env, monkeypatch):
    from app.db import session_scope
    from app.lyrics import service as lyrics_
    from app.lyrics.providers import Found
    from app.models.lyrics import Lyrics

    c = env["client"]
    tid = await _add(artist="Кто-то", title="Песня")
    await _censored(tid, timed=True)
    asked = []

    async def candidates(s, track):
        asked.append(track.id)
        return [Found(source="lrclib", plain="Я б***ь не знаю\nчто делать"),
                Found(source="netease", plain="Я блять не знаю\nчто делать")]

    monkeypatch.setattr(lyrics_, "candidates", candidates)
    await _scan()
    (p,) = await _open(c, "lyrics")
    assert (p["kind"], p["by"], p["sure"], p["to"]) == ("uncensor", "rule", True, "Вернуть 1 слово без цензуры")
    assert p["show"]["pairs"] == [{"was": "Я б***ь не знаю", "to": "Я блять не знаю", "source": "NetEase"}]
    assert "NetEase" in p["why"] and p["show"]["coverage"] == {"fixed": 1, "total": 1}
    assert p["show"]["fix_at"] == [0]  # the place of the line in the text, as the pairs go
    await _scan()
    assert asked == [tid]  # a text is looked up once
    assert (await c.post(f"/api/tidy/proposals/{p['id']}/accept")).status_code == 200
    archived = (await c.get("/api/lyrics/variants", params={"track_id": tid})).json()
    corrected, original = archived
    assert (corrected["source"], original["source"], corrected["parent_id"]) == ("hub", "lrclib", original["variant_id"])
    async with session_scope() as s:
        row = await s.get(Lyrics, tid)
        assert row.lines_json[0]["text"] == "Я блять не знаю" and row.lines_json[0]["words"][1] == {"t": 300, "text": "блять "}
        assert row.lines_json[1] == {"t": 2000, "text": "что делать"} and "блять" in row.search_text
    assert (await c.post(f"/api/tidy/proposals/{p['id']}/revert")).status_code == 200
    async with session_scope() as s:
        row = await s.get(Lyrics, tid)
        assert row.lines_json[0]["words"][1]["text"] == "б***ь " and row.variant_id == original["variant_id"]


async def test_of_the_censored_words_a_mask_fits_the_ai_chooses_by_the_line(env, monkeypatch):
    import json

    from app.ai.llm import LLMClient, LLMUsage
    from app.lyrics import service as lyrics_
    from app.tidy import ai

    c = env["client"]
    tid = await _add(artist="Кто-то", title="Песня")
    await _censored(tid, timed=False)

    async def candidates(s, track):
        return []

    async def call_tool(self, *, user_content, **kw):
        items = json.loads(user_content.split("Items:\n", 1)[1])
        assert items[0]["masks"] == ["б***ь"] and items[0]["context"][1] == "что делать"
        assert items[0]["candidates"] == [["блядь", "блять"]]
        return {"items": [{"id": items[0]["id"], "words": ["блять"], "sure": True}]}, LLMUsage()

    monkeypatch.setattr(lyrics_, "candidates", candidates)
    monkeypatch.setattr(ai, "available", lambda: True)
    monkeypatch.setattr(LLMClient, "call_tool", call_tool)
    await _scan()
    (p,) = await _open(c, "lyrics")
    assert (p["kind"], p["by"], p["sure"], p["why"]) == ("uncensor", "ai", True, "Восстановил ИИ по маске")


async def test_an_ai_guess_outside_the_censored_words_is_never_sure(env, monkeypatch):
    import json

    from app.ai.llm import LLMClient, LLMUsage
    from app.db import session_scope
    from app.lyrics import service as lyrics_
    from app.models.lyrics import Lyrics
    from app.tidy import ai

    c = env["client"]
    tid = await _add(artist="Кто-то", title="Песня")
    async with session_scope() as s:
        s.add(Lyrics(track_id=tid, kind="plain", source="lrclib", plain="не курил т***у", search_text="x"))

    async def candidates(s, track):
        return []

    async def call_tool(self, *, user_content, **kw):
        items = json.loads(user_content.split("Items:\n", 1)[1])
        assert "candidates" not in items[0]
        return {"items": [{"id": items[0]["id"], "words": ["трубку"], "sure": True}]}, LLMUsage()

    monkeypatch.setattr(lyrics_, "candidates", candidates)
    monkeypatch.setattr(ai, "available", lambda: True)
    monkeypatch.setattr(LLMClient, "call_tool", call_tool)
    await _scan()
    (p,) = await _open(c, "lyrics")
    assert (p["by"], p["sure"]) == ("ai", False)
    assert (await c.post("/api/tidy/accept-sure", json={"tab": "lyrics"})).json()["accepted"] == 0


async def test_a_word_the_mask_tells_is_put_back_at_once_with_no_source_asked(env, monkeypatch):
    from app.db import session_scope
    from app.lyrics import service as lyrics_
    from app.models.lyrics import Lyrics

    c = env["client"]
    tid = await _add(artist="Кто-то", title="Song")
    async with session_scope() as s:
        s.add(Lyrics(track_id=tid, kind="plain", source="lrclib", plain="Tell her f*ck that\nso ****ing tired",
                     search_text="x"))
    asked = []

    async def candidates(s, track):
        asked.append(track.id)
        return []

    monkeypatch.setattr(lyrics_, "candidates", candidates)
    await _scan()
    (p,) = await _open(c, "lyrics")
    assert (p["by"], p["sure"], p["why"]) == ("rule", True, "По маске подходит одно слово")
    assert [x["to"] for x in p["show"]["pairs"]] == ["Tell her fuck that", "so fucking tired"]
    assert asked == []  # nothing to ask anybody


async def test_a_censored_word_a_source_puts_in_a_bare_mask_is_sure_another_word_is_not(env, monkeypatch):
    from app.db import session_scope
    from app.lyrics import service as lyrics_
    from app.lyrics.providers import Found
    from app.models.lyrics import Lyrics

    c = env["client"]
    a, b = await _add(artist="X", title="One"), await _add(artist="X", title="Two")
    async with session_scope() as s:
        s.add(Lyrics(track_id=a, kind="plain", source="lrclib", plain="Hot ****, I belong\nla", search_text="x"))
        s.add(Lyrics(track_id=b, kind="plain", source="lrclib", plain="Fake ****, that's that\nla", search_text="x"))

    async def candidates(s, track):
        return [Found(source="netease", plain="Hot nigga, I belong\nla" if track.id == a else "Fake True's, that's that\nla")]

    monkeypatch.setattr(lyrics_, "candidates", candidates)
    await _scan()
    got = {p["subject_id"]: p["sure"] for p in await _open(c, "lyrics")}
    assert got == {a: True, b: False}


def test_unmask_aligned_never_steals_from_other_chorus_lines():
    from app.tidy import rules

    lines = [
        "Yo, Pi'erre, you wanna come out here?",
        "Old money, new ho (beep)",
        "Old money, uh, new ho (what?)",
        "Old money, new ho (what?)",
    ]
    # Same chorus in another source: (beep) at line 1 must not steal (what?) from line 3.
    assert rules.unmask_aligned(lines, list(lines), {1}) == {}
    # Real uncensoring at the exact aligned line still matches (even across blank lines and [Chorus] headers).
    uncensored = ["[Chorus]", "", lines[0], "Old money, new ho shit", lines[2], lines[3]]
    assert rules.unmask_aligned(lines, uncensored, {1}) == {1: rules.Unmasked(("shit",), False)}


async def test_bleep_marker_only_restores_profanity_and_never_steals_adlibs(env, monkeypatch):
    from app.db import session_scope
    from app.lyrics import service as lyrics_
    from app.lyrics.providers import Found
    from app.models.lyrics import Lyrics

    c = env["client"]
    adlib_tid = await _add(artist="Playboi Carti", title="Old Money")
    real_tid = await _add(artist="Artist", title="Real Bleep")
    async with session_scope() as s:
        s.add(Lyrics(
            track_id=adlib_tid, kind="plain", source="musixmatch", search_text="x",
            plain="Old money, new ho (beep)\nOld money, uh, new ho (what?)\nOld money, new ho (what?)",
        ))
        s.add(Lyrics(
            track_id=real_tid, kind="plain", source="musixmatch", search_text="x",
            plain="Just do that (beep)\nnow",
        ))

    async def candidates(s, track):
        if track.id == adlib_tid:
            return [Found(source="lrclib", plain="Old money, new ho (what?)\nOld money, uh, new ho (what?)\nOld money, new ho (what?)")]
        return [Found(source="lrclib", plain="Just do that shit\nnow")]

    monkeypatch.setattr(lyrics_, "candidates", candidates)
    await _scan()
    proposals = await _open(c, "lyrics")
    assert [p["subject_id"] for p in proposals] == [real_tid]
    assert proposals[0]["sure"] is True
    assert proposals[0]["show"]["pairs"][0]["to"] == "Just do that (shit)"


async def test_an_ai_word_that_does_not_fit_the_mask_is_not_offered(env, monkeypatch):
    import json

    from app.ai.llm import LLMClient, LLMUsage
    from app.lyrics import service as lyrics_
    from app.tidy import ai

    c = env["client"]
    tid = await _add(artist="Кто-то", title="Песня")
    await _censored(tid, timed=False)

    async def candidates(s, track):
        return []

    async def call_tool(self, *, user_content, **kw):
        items = json.loads(user_content.split("Items:\n", 1)[1])
        return {"items": [{"id": items[0]["id"], "words": ["блин"], "sure": True}]}, LLMUsage()

    monkeypatch.setattr(lyrics_, "candidates", candidates)
    monkeypatch.setattr(ai, "available", lambda: True)
    monkeypatch.setattr(LLMClient, "call_tool", call_tool)
    await _scan()
    assert await _open(c, "lyrics") == []



async def test_a_proposal_of_something_gone_since_is_no_question(env):
    """A double whose copy was deleted between two look-throughs (from «Файлы»), or whose copy that stays was, is
    not shown nor counted: there is nothing to draw it with, and nothing to decide."""
    import asyncio

    from sqlalchemy import select

    from app.db import session_scope
    from app.library.files import mains
    from app.models.library import Track, TrackApart, TrackFile
    from app.models.tidy import TidyProposal
    from app.tidy import kind_versions, kinds

    c = env["client"]
    ids = [await _add(artist="Кино", title=f"Группа крови {i}") for i in range(6)]
    async with session_scope() as s:
        files = await mains(s, ids)
        for copy, keep in zip(ids[::2], ids[1::2], strict=True):
            await kinds.offer(s, kind="double", subject_type="track", subject_id=copy,
                              was=kind_versions.compared_files(files, copy, keep),
                              to={"keep": keep}, show={"title": "Группа крови"}, by="rule", sure=True,
                              why="Звучат одинаково")
    section = kinds.KINDS["double"].section
    rows = await _open(c, section)
    assert len(rows) == 3
    replaced = next(row["id"] for row in rows if row["subject_id"] == ids[4])
    async with session_scope() as s:
        await s.delete(await s.get(Track, ids[0]))  # the copy that would go: gone already
        await s.delete(await s.get(Track, ids[3]))  # the one that would stay: gone
        files = await mains(s, {ids[5]})
        files[ids[5]].main = False
        await s.flush()
        s.add(TrackFile(track_id=ids[5], uid="replacement", path="new.mp3", main=True))
    async with session_scope() as s:
        # A writer may have a stale row locked. Reads still return the live set.
        locked = await s.scalar(select(TidyProposal).where(TidyProposal.id == replaced).with_for_update())
        assert locked is not None
        replies = await asyncio.wait_for(asyncio.gather(c.get("/api/tidy"), c.get("/api/tidy/proposals"),
                                                        c.get("/api/tidy/marks")), timeout=5)
        assert [response.status_code for response in replies] == [200, 200, 200]
        assert replies[0].json()["total"] == 0
        assert replies[1].json() == replies[2].json() == []
    assert (await c.post(f"/api/tidy/proposals/{replaced}/reject")).status_code == 409
    async with session_scope() as s:
        assert await s.get(TrackApart, (ids[4], ids[5])) is None
    assert await _open(c, section) == []
    assert (await c.get("/api/tidy")).json()["total"] == 0



async def _three_pairs():
    from app.db import session_scope
    from app.models.artists import Artist
    from app.tidy import kinds

    async with session_scope() as s:
        made = [Artist(name=f"курящих нет {i}") for i in range(6)]
        s.add_all(made)
        await s.flush()
        ids = [a.id for a in made]
        for other, into in ((ids[0], ids[1]), (ids[2], ids[3]), (ids[4], ids[5])):
            await kinds.offer(s, kind="artist", subject_type="artist", subject_id=other, was={"apart": True},
                              to={"into": into}, show={"line": "курящих нет"}, by="rule", sure=True, why="Пишутся одинаково")
    return ids


async def test_the_window_of_an_artist_answers_the_question_of_tidy(env):
    """«Привязать», «Это его проект», «Это другой» in the artist's window and in «Наведение порядка» are one answer
    to one question: given in the window, the proposal is answered — in the journal, to be taken back there."""
    from app.db import session_scope
    from app.models.artists import Artist, ArtistApart, ArtistLink
    from app.tidy import kinds

    c = env["client"]
    ids = await _three_pairs()
    section = kinds.KINDS["artist"].section
    assert len(await _open(c, section)) == 3
    # joined into the artist whose window it is — the other way round from how the proposal asked
    assert (await c.post(f"/api/artists/{ids[0]}/merge", json={"other_id": ids[1]})).status_code == 200
    assert (await c.post(f"/api/artists/{ids[3]}/projects", json={"other_id": ids[2]})).status_code == 200
    assert (await c.post(f"/api/artists/{ids[5]}/apart", json={"other_id": ids[4]})).status_code == 200
    assert await _open(c, section) == []
    journal = {x["subject_id"]: x["state"] for x in (await c.get("/api/tidy/journal")).json()}
    assert journal == {ids[1]: "accepted", ids[2]: "accepted", ids[4]: "rejected"}
    async with session_scope() as s:
        assert (await s.get(Artist, ids[1])).merged_into_id == ids[0]
        assert await s.get(ArtistLink, tuple(sorted((ids[2], ids[3])))) is not None
        assert await s.get(ArtistApart, tuple(sorted((ids[4], ids[5])))) is not None


async def test_tidy_answers_two_artists_as_their_window_does(env):
    """The card of two artists has the window's three answers; each is taken back in the journal."""
    from app.db import session_scope
    from app.models.artists import ArtistApart, ArtistLink
    from app.tidy import kinds

    c = env["client"]
    ids = await _three_pairs()
    section = kinds.KINDS["artist"].section
    by = {x["subject_id"]: x["id"] for x in await _open(c, section)}
    r = await c.post(f"/api/tidy/proposals/{by[ids[2]]}/project")
    assert r.status_code == 200 and r.json()["state"] == "accepted", r.text
    assert (await c.post(f"/api/tidy/proposals/{by[ids[4]]}/reject")).json()["state"] == "rejected"
    async with session_scope() as s:
        assert await s.get(ArtistLink, tuple(sorted((ids[2], ids[3])))) is not None
        assert await s.get(ArtistApart, tuple(sorted((ids[4], ids[5])))) is not None
    # the window does not offer «Это другой» again; both taken back, both are questions again
    assert (await c.post(f"/api/tidy/proposals/{by[ids[2]]}/review")).json()["state"] == "open"
    assert (await c.post(f"/api/tidy/proposals/{by[ids[4]]}/review")).json()["state"] == "open"
    async with session_scope() as s:
        assert await s.get(ArtistLink, tuple(sorted((ids[2], ids[3])))) is None
        assert await s.get(ArtistApart, tuple(sorted((ids[4], ids[5])))) is None
    assert len(await _open(c, section)) == 3
    assert (await c.post(f"/api/tidy/proposals/{by[ids[0]]}/project")).status_code == 200
    assert (await c.post(f"/api/tidy/proposals/{by[ids[2]]}/accept")).status_code == 200


@pytest.mark.parametrize(("was", "answer", "kept"), [
    ("Rozovoye vino", "Розовое вино", True),
    ("Splean", "Сплин", True),  # the least alike of the true ones
    ("Kaspiyskiy Gruz", "Каспийский груз", True),
    ("TAXI", "ОБЛАДАЕТ", False),  # the AI put the artist's name in the track's place, sure of it
    ("My Street", "Пабло", False),
    ("Love", "Любовь", False),  # a translation is not the name written in Cyrillic
    ("Kino", "Kino", False),  # nothing in Cyrillic
    ("Rauf & Faik", "Раuf & Faik", False),  # half done: Latin letters left
    ("teiqol", "теиқол", False),  # a letter not of Russian
    ("Okean Elzy", "Океан Ельзі", True),  # Ukrainian letters are Cyrillic of here too
])
def test_the_ai_s_cyrillic_is_held_to_the_name_it_was_asked_of(was, answer, kept):
    from app.tidy.scan_names import _cyrillic_answer

    assert (_cyrillic_answer({"name": answer}, was) == answer) is kept


async def test_the_spelling_an_artist_s_songs_are_written_in_stays(env):
    """«Zemfira» has more tracks, but the songs are Russian: «Земфира» stays. «Эминем» a catalog wrote: «Eminem»
    stays, his songs being in Latin letters."""
    c = env["client"]
    for title in ("Искала", "Хочешь?", "Ариведерчи"):
        await _add(artist="Zemfira", title=title)
    await _add(artist="Земфира", title="Небо Лондона")
    for title in ("Lose Yourself", "Stan"):
        await _add(artist="Eminem", title=title)
    for title in ("Mockingbird", "Without Me", "The Real Slim Shady"):
        await _add(artist="Эминем", title=title)
    await _scan()
    pairs = {(p["show"]["name"], p["show"]["into_name"]) for p in await _open(c, "artists")}
    assert ("Zemfira", "Земфира") in pairs and ("Эминем", "Eminem") in pairs


async def test_a_name_frayed_by_a_tag_never_stays_over_a_clean_one(env):
    """«lovesickle\\» has more tracks, but its backslash is a tag's: the clean «lovesickle» stays."""
    c = env["client"]
    for title in ("One", "Two", "Three"):
        await _add(artist="lovesickle\\", title=title)
    await _add(artist="lovesickle", title="Four")
    await _scan()
    pairs = {(p["show"]["name"], p["show"]["into_name"]) for p in await _open(c, "artists")}
    assert ("lovesickle\\", "lovesickle") in pairs


async def test_the_nightly_look_through_queues_old_texts_to_be_read_against_their_sources(env, monkeypatch):
    """The look-through does not stand while a library's texts are read: it queues the ones it doubts, and they wait
    in «Ждём данных» until the background has read their other sources."""
    from app.db import session_scope
    from app.lyrics import service as lyrics_
    from app.lyrics.providers import Found
    from app.tidy import areas, autopilot, scan

    c = env["client"]
    tid = await _add(artist="Кто-то", title="Песня")
    plain = await _add(artist="Кто-то", title="Другая")
    await _censored(tid, timed=False)
    asked = []

    async def candidates(s, track):
        asked.append(track.id)
        return [Found(source="netease", plain="Я блять не знаю\nчто делать")]

    monkeypatch.setattr(lyrics_, "candidates", candidates)
    async with session_scope() as s:
        await autopilot.set_trust(s, autopilot.Trust(levels=dict.fromkeys(areas.AREAS, "ask")))
    await scan.run()
    assert asked == [] and await _open(c, "lyrics") == []
    waiting = {(w["kind"], w["id"]): w for w in (await c.get("/api/tidy/waiting")).json()}
    assert waiting["track", tid]["reason"] == "В очереди на сверку текста с другими источниками"
    assert ("track", plain) not in waiting  # nothing doubted of it: its sources are not read
    await _read_lyric_sources()
    assert asked == [tid]
    (p,) = await _open(c, "lyrics")
    assert p["kind"] == "uncensor" and p["sure"]
    assert ("track", tid) not in {(w["kind"], w["id"]) for w in (await c.get("/api/tidy/waiting")).json()}


async def test_a_look_through_tells_its_steps_and_what_it_did_as_it_goes(env, monkeypatch):
    from app.events import bus
    from app.tidy import progress

    c = env["client"]
    await _add(artist="Jin", title="Kagerou Days (Official Video)")
    sent: list[dict] = []
    real = bus.broadcast

    def broadcast(event, data):
        if event == progress.EVENT:
            sent.append(dict(data))
        real(event, data)

    monkeypatch.setattr(bus, "broadcast", broadcast)
    monkeypatch.setattr(progress, "FLUSH_S", 0.0)
    await _scan(auto=True)
    steps = [x["key"] for x in sent if x]
    assert steps[0] == "titles" and steps[-1] == "attach"
    assert [k for k, _ in progress.STEPS] == list(dict.fromkeys(steps))  # every step, in its order
    assert any(x.get("did") == [{"id": "titles", "title": "Лишнее в названиях", "count": 1}] for x in sent)
    assert sent[-1] == {}  # over: the page puts the summary back
    o = (await c.get("/api/tidy")).json()
    assert o["progress"] is None and o["reading_texts"] == 0


async def test_a_track_s_name_a_catalog_writes_in_cyrillic_is_put_so_with_no_ai(env):
    """«Novogodnyaya kolybelnaya» of Смешарики: Deezer, whose recording the track is, writes «Новогодняя колыбельная».
    A catalog's name of another reading is no proposal (a film's name in brackets after an English one)."""
    from app.catalog.cache import cache_set
    from app.db import session_scope
    from app.models.library import TrackCatalogRef

    c = env["client"]
    lullaby = await _add(artist="Смешарики", title="Novogodnyaya kolybelnaya")
    english = await _add(artist="Смешарики", title="Only Time")
    async with session_scope() as s:
        s.add(TrackCatalogRef(ref="dz:1537544742", track_id=lullaby))
        s.add(TrackCatalogRef(ref="dz:42", track_id=english))
    await cache_set("dz:track:1537544742", {"title": "Новогодняя колыбельная"}, 3600)
    await cache_set("dz:track:42", {"title": "Only Time (из фильма «Сладкий ноябрь»)"}, 3600)
    await _scan()  # the AI is not set up
    [p] = [p for p in await _open(c, "names") if p["kind"] == "cyrillic"]
    assert (p["subject_id"], p["to"], p["by"], p["sure"]) == (lullaby, "Новогодняя колыбельная", "rule", True)
    assert p["why"] == "Так пишет каталог: «Новогодняя колыбельная»"


async def test_the_ai_is_shown_what_a_track_is_sung_in(env, monkeypatch):
    import json

    from app.ai.llm import LLMClient, LLMUsage
    from app.db import session_scope
    from app.models.lyrics import Lyrics
    from app.tidy import ai

    tid = await _add(artist="Кто-то", title="Pomnish")
    async with session_scope() as s:
        s.add(Lyrics(track_id=tid, kind="plain", source="lrclib", plain="x", search_text="помнишь, как мы\nshine bright\nшли домой"))
    asked: list[dict] = []

    async def call_tool(self, *, user_content, **kw):
        asked.extend(json.loads(user_content.split("Items:\n", 1)[1]))
        return {"items": []}, LLMUsage()

    monkeypatch.setattr(ai, "available", lambda: True)
    monkeypatch.setattr(LLMClient, "call_tool", call_tool)
    await _scan()
    [q] = [q for q in asked if q.get("type") == "track"]
    assert q["lyrics"] == ["помнишь, как мы", "шли домой"]


async def test_a_cyrillic_name_another_artist_has_is_the_question_whether_they_are_one(env, monkeypatch):
    """The AI writes «Egor Kreed» as «Егор Крид» — and «Егор Крид» of music of his own is in the library: no name to
    give, but two records of one person to join."""
    import json

    from app.ai.llm import LLMClient, LLMUsage
    from app.tidy import ai

    c = env["client"]
    await _add(artist="Егор Крид", title="Будильник")
    await _add(artist="Egor Kreed", title="Grustnaya pesnya")

    async def call_tool(self, *, user_content, **kw):
        items = json.loads(user_content.split("Items:\n", 1)[1])
        return {"items": [{"id": q["id"], "name": "Егор Крид", "sure": True, "why": "Транслит"}
                          for q in items if q.get("type") == "artist" and q["name"] == "Egor Kreed"]}, LLMUsage()

    monkeypatch.setattr(ai, "available", lambda: True)
    monkeypatch.setattr(LLMClient, "call_tool", call_tool)
    await _scan()
    names = [p for p in await _open(c, "names") if p["subject_type"] == "artist"]
    assert names == []
    [p] = [p for p in await _open(c, "artists") if p["kind"] == "artist"]
    assert p["show"]["name"] == "Egor Kreed" and p["show"]["into_name"] == "Егор Крид"
    assert "уже есть" in p["why"]


async def test_an_open_name_proposal_another_artist_s_name_since_is_asked_again_as_one_artist(env):
    from sqlalchemy import select

    from app.db import session_scope
    from app.models.artists import Artist
    from app.tidy import kinds

    c = env["client"]
    await _add(artist="Егор Крид", title="Будильник")
    await _add(artist="Egor Kreed", title="Grustnaya pesnya")
    async with session_scope() as s:
        latin = await s.scalar(select(Artist).where(Artist.name == "Egor Kreed"))
        await kinds.offer(s, kind="cyrillic", subject_type="artist", subject_id=latin.id, was={"name": "Egor Kreed"},
                          to={"name": "Егор Крид"}, show={"what": "Исполнитель", "artist_id": latin.id}, by="ai",
                          sure=False, why="Русское имя латиницей")
    await _scan()
    assert [p for p in await _open(c, "names") if p["subject_type"] == "artist"] == []
    [p] = [p for p in await _open(c, "artists") if p["kind"] == "artist"]
    assert (p["subject_id"], p["by"], p["show"]["into_name"]) == (latin.id, "ai", "Егор Крид")


async def test_an_artist_s_page_shows_the_name_proposed_for_them_until_it_is_answered(env):
    from sqlalchemy import select

    from app.db import session_scope
    from app.models.artists import Artist
    from app.tidy import kinds

    c = env["client"]
    await _add(artist="PERMSKY KRAY", title="Sever")
    async with session_scope() as s:
        a = await s.scalar(select(Artist).where(Artist.name == "PERMSKY KRAY"))
        await kinds.offer(s, kind="cyrillic", subject_type="artist", subject_id=a.id, was={"name": "PERMSKY KRAY"},
                          to={"name": "ПЕРМСКИЙ КРАЙ"}, show={"what": "Исполнитель", "artist_id": a.id}, by="ai",
                          sure=False, why="Русская группа латиницей")
    # an artist's name: the artists' tab of the page, its names
    tabs = {x["id"]: [(f["id"], f["count"]) for f in x["fixes"]] for x in (await c.get("/api/tidy")).json()["sections"]}
    assert tabs["artists"] == [("names", 1)] and tabs["tracks"] == []
    card = (await c.get("/api/artists/of", params={"name": "PERMSKY KRAY"})).json()
    proposed = card["proposed_name"]
    assert (proposed["name"], proposed["by"], proposed["why"]) == ("ПЕРМСКИЙ КРАЙ", "ai", "Русская группа латиницей")
    assert (await c.post(f"/api/tidy/proposals/{proposed['proposal_id']}/accept")).status_code == 200
    card = (await c.get("/api/artists/of", params={"name": "ПЕРМСКИЙ КРАЙ"})).json()
    assert card["name"] == "ПЕРМСКИЙ КРАЙ" and card["proposed_name"] is None
