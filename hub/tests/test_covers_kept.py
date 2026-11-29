"""The pictures of an album and of a track: one picture kept once (the better), the main one (★) shown, a track
showing its album's when it has none of its own."""

from __future__ import annotations

import io

from PIL import Image, ImageDraw

from tests.test_flow import download_one
from tests.test_flow import env as env  # the fixture
from tests.test_flow import src_mp3 as src_mp3  # its file


def picture(size: int, colour: str, mark: str = "red") -> bytes:
    """A square picture: a ground and a mark on it, the same at any size."""
    im = Image.new("RGB", (size, size), colour)
    ImageDraw.Draw(im).rectangle((size // 4, size // 4, size // 2, size // 2), fill=mark)
    out = io.BytesIO()
    im.save(out, "JPEG", quality=90)
    return out.getvalue()


async def test_an_album_keeps_one_picture_once_the_better_and_another_beside(env):
    from sqlalchemy import select

    from app.db import session_scope
    from app.models import Track

    c = env["client"]
    await download_one(c, {"artist": "Кино", "title": "Группа крови"})
    async with session_scope() as s:
        t = (await s.execute(select(Track))).scalars().first()
        album_id, track_id = t.album_id, t.id

    def put(data: bytes, source: str):
        return c.put(f"/api/library/albums/{album_id}/cover", files={"file": ("c.jpg", data, "image/jpeg")}, data={"source": source})

    assert (await put(picture(300, "navy"), "upload")).status_code == 200
    assert (await put(picture(900, "navy"), "search")).status_code == 200  # the same picture, larger
    got = (await c.get("/api/library/covers", params={"album_id": album_id})).json()["variants"]
    assert len(got) == 1 and got[0]["width"] == 900 and got[0]["main"]
    assert {x["source"] for x in got[0]["sources"]} >= {"upload", "search"}
    assert (await put(picture(500, "darkgreen", "yellow"), "upload")).status_code == 200  # another picture
    got = (await c.get("/api/library/covers", params={"album_id": album_id})).json()["variants"]
    assert [(v["width"], v["main"]) for v in got] == [(500, True), (900, False)]
    navy = got[1]["id"]
    assert (await c.get(got[1]["url"])).status_code == 200
    r = await c.post(f"/api/library/covers/{navy}/main")
    assert [(v["id"], v["main"]) for v in r.json()["variants"]][0] == (navy, True)
    assert (await c.delete(f"/api/library/covers/{navy}")).status_code == 409  # the main one stays
    other = r.json()["variants"][1]["id"]
    assert [v["id"] for v in (await c.delete(f"/api/library/covers/{other}")).json()["variants"]] == [navy]

    # a track shows its album's picture until it has one of its own; «Как у альбома» brings it back
    r = await c.get("/api/library/covers", params={"track_id": track_id})
    assert r.json()["follows_album"] is True
    own = await c.put(f"/api/library/tracks/{track_id}/cover", files={"file": ("c.jpg", picture(400, "maroon"), "image/jpeg")})
    assert own.status_code == 200
    r = (await c.get("/api/library/covers", params={"track_id": track_id})).json()
    assert (r["follows_album"], r["variants"][0]["main"]) == (False, True)
    r = (await c.post("/api/library/covers/follow", params={"track_id": track_id})).json()
    assert r["follows_album"] is True and 400 in [v["width"] for v in r["variants"]]  # its own one stays to choose from
    assert not any(v["main"] for v in r["variants"])
