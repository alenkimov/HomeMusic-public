"""«Наведение порядка» by itself (`app/tidy/autopilot.py`): what is sure is done where «Доверие» lets it, marked so
and taken back as one look-through; what is asked waits; what is not to be touched is not looked for; the fuse
stops a look-through that would do too much at once."""

from __future__ import annotations

from tests.test_flow import env as env  # the fixture
from tests.test_flow import src_mp3 as src_mp3  # its file
from tests.test_tidy import _add, _open, _scan


async def _trust(levels: dict[str, str] | None = None, fuse: int = 50) -> None:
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
    r = await c.put("/api/tidy/trust", json={"levels": {"titles": "off"}, "fuse": 50})
    assert r.status_code == 200, r.text
    b = await _add(artist="Hayd", title="Superhero [Lyrics]")
    await _scan(auto=True)
    assert b not in [p["subject_id"] for p in await _open(c, "names")]


async def test_the_fuse_stops_a_look_through_that_would_do_too_much_at_once(env):
    c = env["client"]
    ids = [await _add(artist="Jin", title=f"Song {n} (Official Video)") for n in range(3)]
    await _trust(fuse=2)
    await _scan(auto=True)
    assert await _titles(*ids) == ["Song 0", "Song 1", "Song 2 (Official Video)"]
    assert (await c.get("/api/tidy")).json()["fused"] == {"title": 3}
    assert [p["subject_id"] for p in await _open(c, "names")] == [ids[2]]  # waits for a person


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
        return [(a, b, 0.9)]

    monkeypatch.setattr(acoustic, "listen_pairs", pairs)
    await _trust()
    await _scan(auto=True)
    (p,) = [p for p in await _open(c, "versions") if p["kind"] == "listen"]
    assert (p["subject_id"], p["show"]["keep_id"], p["show"]["likeness"], p["sure"]) == (b, a, 90, False)
    assert (await c.post(f"/api/tidy/proposals/{p['id']}/reject")).status_code == 200
    await _scan(auto=True)
    assert not [p for p in await _open(c, "versions") if p["kind"] == "listen"]  # «Разные»: not asked again
    async with session_scope() as s:
        assert await s.get(Track, b) is not None
