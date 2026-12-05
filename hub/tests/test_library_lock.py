"""One library edit at a time — held by the transaction that makes it, to its end."""

from __future__ import annotations

import asyncio
import uuid

import pytest

from app import db
from app.library import editor
from app.models.library import Album


@pytest.fixture
async def albums(hub_env):
    db.init_engine()
    try:
        async with db.session_scope() as s:
            rows = [Album(uid=str(uuid.uuid4()), title=f"Альбом {n}", album_artist="Кино") for n in (1, 2)]
            s.add_all(rows)
            await s.flush()
            ids = [a.id for a in rows]
        yield ids
    finally:
        await db.dispose()


async def test_an_edit_that_goes_on_to_the_next_album_is_not_waited_for_forever(albums):
    """An edit (an artist's music written in their name) changes one album and goes on to the next, in one
    transaction; another edit of the first album comes in between. It waits for the first edit's transaction — not
    for a lock the first one let go of while its album row stayed locked, which the first one then waited for."""
    first, second = albums
    took_first = asyncio.Event()

    async def rewrite() -> None:
        async with db.session_scope() as s:
            await editor.update_album(s, await s.get(Album, first), album_artist="КИНО")
            took_first.set()
            await asyncio.sleep(0.5)  # the other edit comes now, and waits
            await editor.update_album(s, await s.get(Album, second), album_artist="КИНО")

    async def rename() -> None:
        await took_first.wait()
        async with db.session_scope() as s:
            await editor.update_album(s, await s.get(Album, first), title="Группа крови")

    await asyncio.wait_for(asyncio.gather(rewrite(), rename()), timeout=10)
    async with db.session_scope() as s:
        a, b = await s.get(Album, first), await s.get(Album, second)
        assert (a.title, a.album_artist, b.album_artist) == ("Группа крови", "КИНО", "КИНО")


async def test_album_path_alias_keeps_the_file_and_navidrome_link(albums):
    from app.library.files import main_of
    from app.library.layout import library_abs
    from tests.support import filed_track

    before = "Кино/Альбом 1/song.mp3"
    after = "КИНО/Альбом 1/song.mp3"
    file, alias = library_abs(before), library_abs(after)
    file.parent.mkdir(parents=True)
    file.write_bytes(b"audio")
    if not alias.exists():
        alias.parent.mkdir(parents=True)
        alias.hardlink_to(file)
    async with db.session_scope() as s:
        album = await s.get(Album, albums[0])
        album.album_artist = "КИНО"
        track = filed_track(path=before, artist="Кино", title="Song", fingerprint="кино|song", nd_song_id="same-song")
        s.add(track)
        await s.flush()
        await editor.relocate_track(s, track, album, retag=False)
        kept = await main_of(s, track.id)
        assert kept.path == before
        assert kept.nd_song_id == "same-song"
    assert file.read_bytes() == b"audio"
    assert sorted(p.name for p in alias.parent.iterdir()) == ["song.mp3"]
