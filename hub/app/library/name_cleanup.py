"""The library's names cleaned of the credits written into them (`app.library.titles` says how): what is left to
clean, and the run that cleans it — the rows, the files' tags, each change written down."""

from __future__ import annotations

import re
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app import audit
from app.library import album_names, artists, editor, track_names
from app.library.titles import clean, with_guests
from app.matching.normalize import fingerprint
from app.models.library import Album, LibraryEvent, Track


async def pending(s: AsyncSession) -> list[dict[str, Any]]:
    """The library's tracks whose names carry a credit (or are a file's name): what each would be called, who would
    be added to its artists, who made its beat. The names a listener put right by hand are not among them."""
    out: list[dict[str, Any]] = []
    for t in (await s.execute(select(Track).where(Track.renamed_at.is_(None)).order_by(Track.id))).scalars():
        title, artist = _of_file(t.title, t.artist or "")
        name, guests, producers = clean(title)
        if name == t.title and artist == (t.artist or ""):
            continue
        line, _ = with_guests(artist, None, guests)
        out.append({"track_id": t.id, "was": t.title, "title": name, "artist_was": t.artist, "artist": line,
                    "producer": ", ".join(producers) or None})
    return out


async def pending_albums(s: AsyncSession) -> list[tuple[int, str, str]]:
    """The library's albums whose names carry a credit («Superlove (feat. Oh Wonder)» of a single): (the album, its
    name, the name it would have). Not one a listener named by hand."""

    by_hand = set((await s.execute(select(LibraryEvent.entity_id).where(
        LibraryEvent.entity_type == "album",
        LibraryEvent.actor_kind == "user",
        LibraryEvent.diff_json.has_key("title"),
    ))).scalars())
    out = []
    for a in (await s.execute(select(Album).order_by(Album.id))).scalars():
        name, _, _ = clean(a.title)
        if name != a.title and a.id not in by_hand:
            out.append((a.id, a.title, name))
    return out


async def apply(s: AsyncSession, user_id: int | None = None) -> int:
    """Clean the names of the library's tracks (`pending`) and albums (`pending_albums`): the rows and the files'
    tags, each change written down; the name each had stays one of its names (it is found by it). Returns how many
    changed. It may be run again: what is clean already is left."""

    n = 0
    for row in await pending(s):
        t = await s.get(Track, row["track_id"])
        if t is None:
            continue
        changes: dict[str, list[Any]] = {}
        fields: dict[str, Any] = {}
        if row["title"] != t.title:
            changes["title"], fields["title"] = [t.title, row["title"]], row["title"]
        if row["artist"] != t.artist:
            changes["artist"], fields["artist"] = [t.artist, row["artist"]], row["artist"]
        if row["producer"] and not t.producer:  # into the row and the file's tag with the names
            changes["producer"] = [None, row["producer"]]
            fields["producer"] = row["producer"]
        if not fields:
            continue
        await editor.update_track(s, t, **fields)
        t.fingerprint = fingerprint(t.artist, t.title)
        if "artist" in fields:
            await artists.credit_track(s, t)
        if "title" in fields:
            await track_names.add_title(s, t, row["was"], "renamed")
        audit.record_edit(s, "track", t.id, changes, user_id=user_id, reason="Очистка названия")
        n += 1
    for album_id, was, name in await pending_albums(s):
        a = await s.get(Album, album_id)
        if a is None:
            continue
        await editor.update_album(s, a, title=name)
        await album_names.renamed(s, a, was)
        audit.record_edit(s, "album", a.id, {"title": [was, name]}, user_id=user_id, reason="Очистка названия альбома")
        n += 1
    await s.flush()
    return n


_AUDIO = re.compile(r"\.(?:mp3|m4a|flac|opus|ogg|wav|aac)$", re.IGNORECASE)


def _of_file(title: str, artist: str) -> tuple[str, str]:
    """A name that is a file's name — «Vaundy - 踊り子 Odoriko Dancer.mp3»: (the name, the artist) out of it."""
    if not _AUDIO.search(title):
        return title, artist
    stem = _AUDIO.sub("", title).strip()
    head, sep, rest = stem.partition(" - ")
    if sep and not artist.strip() and head.strip() and rest.strip():
        return rest.strip(), head.strip()
    return stem, artist
