"""What listeners put right: a track's name and artists, its own cover, an album's cover — for everyone here.

A name is a correction, not a taste («(Remastered 2019)» gone, a typo, a transliteration): the track has one name
for the whole server, written into its file, so the search, a shared link, the lyrics and an app that talks to
Navidrome all know it by the same. Anybody signed in may change it. So that this does not become a mess, every change
is written down (`edits`: who, when, what it was and what it is) — the last one is shown beside the name — and what
the catalog calls the track is kept with it (`Track.catalog`), to go back to.

A track renamed by hand says so (`renamed_at`): the lists the catalog answers (a search, an album's page) then show
the Hub's name of it, not the catalog's. A track may have a cover of its own (`track_covers`) where the album's is
not its — a single put into a collection, a file that came without a picture; it is in the file too.
"""

from __future__ import annotations

import asyncio
import secrets
from datetime import datetime
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.library import album_names, editor, tagger
from app.library.artwork import album_cover_url
from app.library.files import main_of
from app.library.importer import library_abs
from app.models import Album, AlbumArtist, Artist, Edit, Track, TrackArtist, TrackCover, User, utcnow
from app.schema import Schema

NAMES = ("title", "artist")


def _journal(s: AsyncSession, user_id: int, kind: str, target_id: int, changes: dict[str, list[Any]]) -> None:
    if changes:
        s.add(Edit(target_type=kind, target_id=target_id, user_id=user_id, changes_json=changes))


async def update_track(s: AsyncSession, user: User, track: Track, **fields: Any) -> Track:
    """Change the track's fields (the names, the number, the genre…) and write it down."""
    from app.library import artists

    fields = {k: (v.strip() if isinstance(v, str) else v) for k, v in fields.items() if v is not None}
    if fields.get("artist"):  # written in the artists' names, whatever spelling was typed
        fields["artist"] = (await artists.credits(s, fields["artist"], artists.refs_of(track.catalog), "manual"))[0]
    changes = {k: [getattr(track, k), v] for k, v in fields.items() if getattr(track, k) != v}
    if not changes:
        return track
    if any(k in NAMES for k in changes) and not (fields.get("title", track.title) and fields.get("artist", track.artist)):
        raise ValueError("У трека должны быть название и исполнитель")
    if "artist" in changes:
        await editor.lock_library(s)
        track.artist = changes["artist"][1]
        track.renamed_at = utcnow()
        await artists.credit_track(s, track)
        people = (await artists.track_credits(s, [track.id])).get(track.id, [])
        await editor.retag_credits(s, track, track.artist, [a.name for a in people])
    other = {k: v[1] for k, v in changes.items() if k != "artist"}
    if other:
        await editor.update_track(s, track, **other)
    if any(k in NAMES for k in changes):
        track.renamed_at = utcnow()
    if "title" in changes:  # the name it had is one it is still found by
        await artists.renamed(s, track, changes["title"][0])
    _journal(s, user.id, "track", track.id, changes)
    await s.flush()
    return track


async def update_album(s: AsyncSession, user: User, album: Album, **fields: Any) -> Album:
    fields = {k: (v.strip() if isinstance(v, str) else v) for k, v in fields.items() if v is not None}
    changes = {k: [getattr(album, k), v] for k, v in fields.items() if getattr(album, k) != v}
    if changes:
        await editor.update_album(s, album, **{k: v[1] for k, v in changes.items()})
        if "title" in changes:
            await album_names.renamed(s, album, changes["title"][0])
        _journal(s, user.id, "album", album.id, changes)
        await s.flush()
    return album


async def set_album_cover(s: AsyncSession, user: User, album: Album, image: bytes,
                          source: dict[str, Any] | None = None) -> Album:
    """The album's cover, for everyone and in its files — kept among its pictures as the main one (`covers_kept`;
    `source`: where it came from, none: one of them chosen again)."""
    from app.library import covers_kept

    await editor.set_album_cover(s, album, image)
    await covers_kept.add(s, "album", album.id, image, source, main=True, user_id=user.id)
    _journal(s, user.id, "album", album.id, {"cover": [None, "new"]})
    await s.flush()
    return album


async def track_cover(s: AsyncSession, track_id: int) -> bytes | None:
    return (await s.execute(select(TrackCover.image).where(TrackCover.track_id == track_id))).scalar_one_or_none()


async def keep_track_cover(s: AsyncSession, track: Track, image: bytes | None, prepared: bytes | None,
                           source: dict[str, Any] | None, user_id: int | None) -> None:
    from app.library import covers_kept

    if image is not None:
        await covers_kept.add(s, "track", track.id, image, source, main=True, user_id=user_id)
    else:
        await covers_kept.unmain(s, "track", track.id)
    await s.execute(delete(TrackCover).where(TrackCover.track_id == track.id))
    track.cover_key = secrets.token_hex(4) if prepared is not None else None
    if prepared is not None:
        s.add(TrackCover(track_id=track.id, image=prepared))


async def set_track_cover(s: AsyncSession, user: User, track: Track, image: bytes | None,
                          source: dict[str, Any] | None = None) -> Track:
    """The track's own cover (None: no cover of its own any more — the album's again). It goes into the file too,
    and is kept among its pictures as the main one (`covers_kept`)."""
    cover = await asyncio.to_thread(tagger.prepare_cover, image) if image is not None else None
    await keep_track_cover(s, track, image, cover, source, user.id)
    file = await main_of(s, track.id)
    if file is not None:
        p = library_abs(file.path)
        if p.is_file():
            shown = cover
            if shown is None and track.album_id:  # back to the album's picture
                album = await s.get(Album, track.album_id)
                shown = await editor._album_cover(album) if album is not None else None
            await editor.lock_library(s)
            await asyncio.to_thread(tagger.update_tags, p, cover=shown)
    _journal(s, user.id, "track", track.id, {"cover": [None, "new" if cover is not None else "album"]})
    await s.flush()
    return track


class EditOut(Schema):
    """A change somebody made to a track: each field as it was and as it became."""

    id: int
    by: str | None
    at: datetime
    changes: dict[str, tuple[Any, Any]]  # field -> (was, became): a name, a number, a list of artists…


async def history(s: AsyncSession, track_id: int, limit: int = 30) -> list[EditOut]:
    """What was changed of the track, the latest first: who, when, and each field as it was and as it became."""
    rows = (await s.execute(
        select(Edit, User.nd_username).join(User, User.id == Edit.user_id, isouter=True)
        .where(Edit.target_type == "track", Edit.target_id == track_id).order_by(Edit.id.desc()).limit(limit))).all()
    return [EditOut(id=e.id, by=who, at=e.created_at, changes=e.changes_json) for e, who in rows]


def cover_url(track: Track) -> str | None:
    return f"/api/library/tracks/{track.id}/cover?v={track.cover_key}" if track.cover_key else None


ARTIST_FIXED = ("Исполнитель из каталога — здесь его не переименовать. Чтобы он назывался иначе, переименуйте "
                "самого исполнителя на его странице")


def from_catalog(track: Track) -> bool:
    """A song of a catalog: who sings it is the catalog's — an artist is renamed as an artist (their names, on their
    page), so that every song of theirs follows; never one song's tag by hand."""
    cat = track.catalog or {}
    return bool(cat.get("ref") or cat.get("title"))


def catalog_artist(track: Track) -> str | None:
    cat = track.catalog or {}
    return ", ".join(cat.get("artists") or []) or cat.get("artist")


async def info(s: AsyncSession, track: Track) -> dict[str, Any]:
    """What the window of a track's names shows: the names, what the catalog calls it, who changed it last."""
    cat = track.catalog or {}
    last = (await s.execute(
        select(Edit, User.nd_username).join(User, User.id == Edit.user_id, isouter=True)
        .where(Edit.target_type == "track", Edit.target_id == track.id).order_by(Edit.id.desc()).limit(1))).first()
    album = await s.get(Album, track.album_id) if track.album_id else None
    return {
        "track_id": track.id, "title": track.title, "artist": track.artist,
        "catalog_title": cat.get("title"), "catalog_artist": catalog_artist(track),
        "renamed": track.renamed_at is not None,
        "from_catalog": from_catalog(track),
        "last_by": last[1] if last else None, "last_at": last[0].created_at if last else None,
        "own_cover": track.cover_key is not None,
        "cover_url": cover_url(track) or (album_cover_url(album) if album else None)
                     or cat.get("cover_url") or cat.get("cover_small_url"),
        "album_id": album.id if album is not None else None, "album_title": album.title if album is not None else None,
        "has_file": await main_of(s, track.id) is not None,
        "producer": track.producer,
        "names": await _other_names(s, track),
    }


async def _other_names(s: AsyncSession, track: Track) -> list[dict[str, Any]]:
    from app.library import artists

    return await artists.titles(s, track)


# ---------------------------------------------------------------- who an album or a track of one's own is by
# The artists of a catalog's release are the catalog's (renamed as an artist, on their page); an album or a track a
# person put in the library with no catalog's record is theirs to say who it is by: these change its artists.


async def artists_of_album(s: AsyncSession, album: Album) -> list[Artist]:
    rows = (await s.execute(select(Artist).join(AlbumArtist, AlbumArtist.artist_id == Artist.id)
                            .where(AlbumArtist.album_id == album.id).order_by(AlbumArtist.position))).scalars().all()
    return list(rows)


async def artists_of_track(s: AsyncSession, track: Track) -> tuple[list[Artist], list[Artist]]:
    """Its artists and its guests (those after «feat.» in its line)."""
    from app.library.credits import main_count

    rows = list((await s.execute(select(Artist).join(TrackArtist, TrackArtist.artist_id == Artist.id)
                                 .where(TrackArtist.track_id == track.id).order_by(TrackArtist.position))).scalars().all())
    n = main_count(track.artist) or len(rows)
    return rows[:n], rows[n:]


async def picked(s: AsyncSession, picks: list[dict[str, Any]]) -> list[Artist]:
    """The artists picked in a form: one the Hub has (`id`), or a name — the artist of that spelling, or a new one."""
    from app.library import artists

    out: list[Artist] = []
    for p in picks:
        a = await artists.by_id(s, int(p["id"])) if p.get("id") else await artists.who(s, str(p.get("name") or ""), source="manual")
        if a is None:
            raise ValueError("Такого исполнителя нет")
        if a.id not in {x.id for x in out}:
            out.append(a)
    if not out:
        raise ValueError("Нужен хотя бы один исполнитель")
    return out


async def set_track_artists(s: AsyncSession, user: User, track: Track, main: list[Artist], feat: list[Artist]) -> bool:
    """Say who the track is by, its guests after; its line and its files follow. Returns whether anything changed."""
    from app.library import artists
    from app.library.credits import line_of

    feat = [a for a in feat if a.id not in {m.id for m in main}]
    line = line_of([a.name for a in main], [a.name for a in feat])
    had = await artists_of_track(s, track)
    if line == track.artist and [a.id for a in had[0]] == [a.id for a in main] and [a.id for a in had[1]] == [a.id for a in feat]:
        return False
    changes = {"artist": [track.artist, line]} if line != track.artist else {}
    await editor.retag_credits(s, track, line, [a.name for a in [*main, *feat]])
    track.renamed_at = utcnow()
    await artists.credit_track(s, track, [*main, *feat])
    _journal(s, user.id, "track", track.id, changes or {"artists": [[a.name for a in [*had[0], *had[1]]], [a.name for a in [*main, *feat]]]})
    await s.flush()
    return True


async def set_album_artists(s: AsyncSession, user: User, album: Album, theirs: list[Artist], *, tracks: bool) -> int:
    """Say who the album is by. `tracks`: its tracks that were by the album's artists are by these now (their guests
    stay). Returns how many tracks changed."""
    from app.library import artists

    was = [a.id for a in await artists_of_album(s, album)]
    line = ", ".join(a.name for a in theirs)
    if line != album.album_artist:
        await update_album(s, user, album, album_artist=line)
    await artists.credit_album(s, album, theirs)
    n = 0
    if tracks and was != [a.id for a in theirs]:
        for t in (await s.execute(select(Track).where(Track.album_id == album.id).order_by(Track.id))).scalars().all():
            main, feat = await artists_of_track(s, t)
            if [a.id for a in main] == was:
                n += await set_track_artists(s, user, t, theirs, feat)
    await s.flush()
    return n
