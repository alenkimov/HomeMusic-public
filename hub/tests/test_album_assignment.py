from __future__ import annotations

from io import BytesIO

import pytest
from PIL import Image
from sqlalchemy import select

from app.db import session_scope
from app.library import tagger
from app.library.tracks import bind_refs
from app.models.library import LibraryEvent, Track
from tests.test_flow import env as env
from tests.test_flow import make_mp3
from tests.test_flow import pytestmark as pytestmark
from tests.test_flow import src_mp3 as src_mp3


def _image(color: str) -> bytes:
    data = BytesIO()
    Image.new("RGB", (96, 96), color).save(data, "JPEG")
    return data.getvalue()


async def test_manual_album_assignment_preserves_the_tracks_own_picture(env, tmp_path):
    from app.catalog.release_matches import pixels, same_picture

    client = env["client"]
    cover = _image("cornflowerblue")
    source = make_mp3(tmp_path / "solo.mp3", seconds=2)
    tagger.write_tags(source, tagger.TagData(title="Песня", artist="Пример", album="Рекламная вставка", cover=cover))
    uploaded = await client.post("/api/uploads", files={"files": ("solo.mp3", source.read_bytes(), "audio/mpeg")})
    assert uploaded.status_code == 200, uploaded.text
    upload_id = uploaded.json()[0]["id"]
    result = await client.post("/api/uploads/commit", json={
        "tracks": [{"upload_id": upload_id, "artist": "Пример", "title": "Песня"}],
    })
    assert result.status_code == 200 and result.json()["album_ids"] == [], result.text
    (track_id,) = result.json()["track_ids"]
    album_url = f"/api/library/tracks/{track_id}/album"
    cover_url = f"/api/library/tracks/{track_id}/cover"
    assert (await client.get(album_url)).json() == {"album_id": None, "title": None, "can_change": True}
    assert same_picture(pixels((await client.get(cover_url)).content), pixels(cover))
    async with session_scope() as s:
        event = await s.scalar(select(LibraryEvent).where(
            LibraryEvent.entity_type == "track", LibraryEvent.entity_id == track_id, LibraryEvent.category == "file"
        ))
        assert event is not None and event.file_data["original_album"] == "Рекламная вставка"

    async def create(title: str, picture: bytes) -> int:
        response = await client.post("/api/library/albums", json={"title": title, "album_artist": "Пример"})
        album_id = response.json()["id"]
        response = await client.put(f"/api/library/albums/{album_id}/cover", files={"file": ("cover.jpg", picture, "image/jpeg")})
        assert response.status_code == 200, response.text
        return album_id

    matching = await create("Подходящий релиз", cover)
    other = await create("Другой релиз", _image("darkred"))
    suggested = await client.get(f"/api/library/tracks/{track_id}/album-suggestions")
    assert suggested.status_code == 200, suggested.text
    assert [(a["album_id"], a["cover_match"]) for a in suggested.json()] == [(matching, True), (other, False)]
    assert (await client.get(album_url)).json()["album_id"] is None

    assigned = await client.put(album_url, json={"album_id": matching})
    assert assigned.status_code == 200 and assigned.json()["album_id"] == matching, assigned.text
    assert same_picture(pixels((await client.get(cover_url)).content), pixels(cover))
    [path] = list((env["music"] / "library").rglob("*.mp3"))
    assert tagger.read_tags(path)["album"] == "Подходящий релиз"

    cleared = await client.put(album_url, json={"album_id": None})
    assert cleared.status_code == 200 and cleared.json()["album_id"] is None, cleared.text
    assert same_picture(pixels((await client.get(cover_url)).content), pixels(cover))
    assert (await client.get(f"/api/library/albums/{matching}/cover")).status_code == 200
    [path] = list((env["music"] / "library").rglob("*.mp3"))
    assert tagger.read_tags(path)["album"] is None


@pytest.mark.parametrize("linked_by", ["primary", "alias"])
async def test_catalog_album_cannot_be_changed_even_by_an_admin(env, linked_by):
    client = env["client"]
    old = (await client.post("/api/library/albums", json={"title": "Старый", "album_artist": "А"})).json()["id"]
    new = (await client.post("/api/library/albums", json={"title": "Новый", "album_artist": "А"})).json()["id"]
    async with session_scope() as s:
        protected = Track(title="A", artist="А", album="Старый", album_id=old, fingerprint="a|a",
                          ref="sp:protected" if linked_by == "primary" else None)
        loose = Track(title="B", artist="А", fingerprint="a|b", ref="file:ytdlp:x",
                      catalog={"ref": "file:ytdlp:x", "title": "B", "source": "file"})
        s.add_all([protected, loose])
        await s.flush()
        track_id, local_id = protected.id, loose.id
        if linked_by == "alias":
            await bind_refs(s, protected, ["ym:42"])

    url = f"/api/library/tracks/{track_id}/album"
    assert (await client.get(url)).json()["can_change"] is False
    assert (await client.put(url, json={"album_id": None})).status_code == 409
    assert (await client.put(url, json={"album_id": new})).status_code == 409
    response = await client.post("/api/library/tracks/move", json={"album_id": new, "track_ids": [local_id, track_id]})
    assert response.status_code == 409, response.text
    assert (await client.get(url)).json()["album_id"] == old
    assert (await client.get(f"/api/library/tracks/{local_id}/album")).json() == {
        "album_id": None, "title": None, "can_change": True,
    }
