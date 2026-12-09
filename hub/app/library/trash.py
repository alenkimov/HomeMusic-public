"""«Корзина»: a deleted track can be brought back while its file is still kept.

Deleting a track moves its files to `.trash/<date>/…` (stirred out after `trash_days`) and deletes the track with
everything that hangs on it. So that it can come back as it was, what is deleted is written down first
(`trashed_tracks`): the track itself, its files and where each went, its album when the album goes with its last
    track, the places it had in playlists («Любимое» among them), its tags, its lyrics and its cover. Bringing it
    back puts the files where they were and makes all of that again under the track's old id while nothing has taken it, so what
names the track by its id (the listens, the downloads) is the track's again. A row whose files have been stirred
out is dropped with them.
"""

from __future__ import annotations

import asyncio
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import Date, DateTime, LargeBinary, delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app import audit
from app.config import get_settings
from app.library import files as library_files
from app.library import versions
from app.library.layout import library_abs, lock_library, move_file, unique_path
from app.lyrics import archive
from app.models.accounts import User
from app.models.base import utcnow
from app.models.library import Album, LibraryEvent, Track, TrackCover, TrackFile, TrashedTrack
from app.models.playlists import Playlist, PlaylistItem
from app.models.tags import Tag, TrackTag
from app.schema import Schema


def row_of(obj: Any) -> dict[str, Any]:
    """A row as JSON: its table's columns, dates as text. What is bytes is left out (the picture of a file's sound:
    drawn again when the file is back)."""
    out = {}
    for c in obj.__table__.columns:
        if isinstance(c.type, LargeBinary):
            continue
        v = getattr(obj, c.name)
        out[c.name] = v.isoformat() if isinstance(v, (date, datetime)) else v
    return out


def back_of(model: Any, data: dict[str, Any]) -> dict[str, Any]:
    """The columns of `model` out of what `_row` made, dates read back; a column the table has got since is left to
    its default, one it has lost is dropped."""
    out = {}
    for c in model.__table__.columns:
        if c.name not in data:
            continue
        v = data[c.name]
        if v is not None and isinstance(c.type, DateTime):
            v = datetime.fromisoformat(v)
        elif v is not None and isinstance(c.type, Date):
            v = date.fromisoformat(v)
        out[c.name] = v
    return out


async def hung_on(s: AsyncSession, track_id: int) -> dict[str, Any]:
    """Snapshot playlist positions, tags and lyrics for `hang_back`."""

    places = [{"playlist_id": i.playlist_id, "position": i.position, "added_at": i.added_at.isoformat()}
              for i in (await s.execute(select(PlaylistItem).where(PlaylistItem.track_id == track_id))).scalars()]
    tags = [{"tag_id": t.tag_id, "auto": t.auto}
            for t in (await s.execute(select(TrackTag).where(TrackTag.track_id == track_id))).scalars()]
    return {"playlists": places, "tags": tags, "lyrics": await archive.snapshot(s, track_id)}


async def hang_back(s: AsyncSession, track: Track, hung: dict[str, Any]) -> None:
    """What `hung_on` wrote, on the track again: the places of the playlists there still are, the tags still made."""

    lists = set((await s.execute(select(Playlist.id).where(
        Playlist.id.in_({p["playlist_id"] for p in hung.get("playlists") or []})))).scalars())
    for p in hung.get("playlists") or []:
        if p["playlist_id"] in lists:
            s.add(PlaylistItem(playlist_id=p["playlist_id"], track_id=track.id, position=p["position"],
                               added_at=datetime.fromisoformat(p["added_at"])))
    tags = set((await s.execute(select(Tag.id).where(Tag.id.in_({t["tag_id"] for t in hung.get("tags") or []})))).scalars())
    for t in hung.get("tags") or []:
        if t["tag_id"] in tags:
            s.add(TrackTag(track_id=track.id, tag_id=t["tag_id"], auto=bool(t.get("auto"))))
    if lyrics := hung.get("lyrics"):
        await archive.restore(s, track.id, lyrics)
    await s.flush()


async def remember(s: AsyncSession, track: Track, moved: dict[int, str], user_id: int | None,
                   album: Album | None) -> None:
    """Write down a track that is being deleted. `moved`: file id -> where its file went (absolute); `album`: its
    album, when the album goes with it."""
    files = [dict(row_of(f), trash_path=moved.get(f.id)) for f in (await s.execute(
        select(TrackFile).where(TrackFile.track_id == track.id))).scalars()]
    hung = await hung_on(s, track.id)
    cover = (await s.execute(select(TrackCover.image).where(TrackCover.track_id == track.id))).scalar_one_or_none()
    all_events, _ = await audit.query_history(s, "track", track.id, limit=200)
    journal = [row_of(e) for e in all_events]
    await audit.delete_for(s, "track", track.id)
    s.add(TrashedTrack(
        track_id=track.id, title=track.title, artist=track.artist, album=track.album, deleted_by=user_id,
        data_json={"track": row_of(track), "files": files, "journal": journal, **hung,
                   "version_label": await versions.label_of(s, track.id),
                   "album": row_of(album) if album is not None else None},
        cover=cover))


class TrashedOut(Schema):
    """A track whose file was deleted lately and is still kept («Корзина»)."""

    id: int
    title: str
    version_label: str | None
    artist: str
    album: str | None
    deleted_by: str | None
    deleted_at: datetime
    days_left: int
    playlists: int  # how many playlists it stood in


async def listed(s: AsyncSession) -> list[TrashedOut]:
    days = get_settings().cfg.library.trash_days
    rows = (await s.execute(select(TrashedTrack, User.nd_username).join(User, User.id == TrashedTrack.deleted_by, isouter=True)
                            .order_by(TrashedTrack.id.desc()))).all()
    now = utcnow()
    return [TrashedOut(id=t.id, title=t.title, artist=t.artist, album=t.album, deleted_by=who,
                       version_label=(t.data_json or {}).get("version_label"),
                       deleted_at=t.deleted_at, days_left=max(0, days - (now - t.deleted_at).days),
                       playlists=len((t.data_json or {}).get("playlists") or [])) for t, who in rows]


async def revive(s: AsyncSession, track: dict[str, Any], album: dict[str, Any] | None) -> Track:
    """The row of a track that went, made again of what `row_of` wrote of it (no files, nothing that hung on it):
    under its old id while nothing has taken it; with its album, when that went with its last track (`album`)."""
    tr = back_of(Track, track)
    if tr.get("album_id") and await s.get(Album, tr["album_id"]) is None:
        if album:
            s.add(Album(**back_of(Album, album)))  # it went with its last track: it comes back with it
        else:
            tr["album_id"] = None
    if await s.get(Track, tr["id"]) is not None:  # the id was taken since: a track of its own, then
        tr.pop("id")
    if tr.get("ref") and (await s.execute(select(Track.id).where(Track.ref == tr["ref"]))).first():
        tr["ref"] = None  # the song was met anew meanwhile; this is the file's track
    out = Track(**tr)
    s.add(out)
    await s.flush()
    return out


async def restore(s: AsyncSession, row: TrashedTrack) -> Track:
    """Bring the track back: its files to where they were, and what hung on it. Raises ValueError when none of its
    files is kept any more."""
    data = row.data_json or {}
    kept = [f for f in data.get("files") or [] if f.get("trash_path") and Path(f["trash_path"]).is_file()]
    if not kept:
        raise ValueError("Файл уже стёрт из корзины — вернуть нечего")
    await lock_library(s)
    track = await revive(s, data["track"], data.get("album"))
    new_ids: dict[int, int] = {}
    for f in kept:
        dest = library_abs(f["path"])
        if dest.exists():
            dest = unique_path(dest.parent, dest.name)
        await asyncio.to_thread(move_file, Path(f["trash_path"]), dest)
        cols = back_of(TrackFile, f)
        cols.pop("id", None)
        cols.update(track_id=track.id, path=dest.relative_to(library_abs("")).as_posix(), nd_song_id=None, main=False)
        back = TrackFile(**cols)
        s.add(back)
        await s.flush()
        new_ids[f["id"]] = back.id
    # its journal comes back with it, the files in it named by their new rows; the main one is the one that was,
    # else (it was not kept) the newest of those back
    journal = data.get("journal") or []
    uid_set = {e.get("actor_user_id") or e.get("user_id") for e in journal if e.get("actor_user_id") or e.get("user_id")}
    people = set((await s.execute(select(User.id).where(User.id.in_(uid_set)))).scalars()) if uid_set else set()
    for e in reversed(journal):  # written latest first
        if "entity_type" in e:
            cols = back_of(LibraryEvent, e)
            cols.pop("id", None)
            uid = cols.get("actor_user_id")
            cols.update(
                entity_type="track",
                entity_id=track.id,
                file_id=new_ids.get(e.get("file_id")),
                download_item_id=None,
                star_from=None,
                actor_user_id=uid if uid in people else None,
            )
            s.add(LibraryEvent(**cols))
        else:
            # Legacy TrashedTrack snapshot from before library_events migration.
            uid = e.get("user_id")
            audit.record(
                s,
                "track",
                track.id,
                category="file",
                kind=f"file.{e.get('kind') or 'added'}",
                meta={"file": e.get("file") or {}, "why": e.get("why") or ""},
                actor_user_id=uid if uid in people else None,
                file_id=new_ids.get(e.get("file_id")),
                trash_path=e.get("trash_path"),
                at=datetime.fromisoformat(e["at"]) if isinstance(e.get("at"), str) else None,
            )
    was_main = next((new_ids[f["id"]] for f in kept if f.get("main")), None)
    main = await s.get(TrackFile, was_main or max(new_ids.values()))
    if main is None:
        raise ValueError("Не удалось восстановить главный файл трека")
    main.main = True
    await s.flush()
    await library_files.note(s, track.id, "restored", file=main, why="listener")
    await hang_back(s, track, data)
    if row.cover and track.cover_key:
        s.add(TrackCover(track_id=track.id, image=row.cover))
    elif track.cover_key:
        track.cover_key = None
    await s.delete(row)
    await s.flush()
    return track


async def purge(s: AsyncSession, days: int) -> int:
    """Drop what was written down of tracks whose files have been stirred out of the trash."""
    res = await s.execute(delete(TrashedTrack).where(TrashedTrack.deleted_at < utcnow() - timedelta(days=days)))
    return res.rowcount or 0
