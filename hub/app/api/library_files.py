"""Own library: a track's files — finding one, which is main, the trash — and where a track came from."""

from __future__ import annotations

from pathlib import PurePosixPath

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app import playlists
from app.api.library import _after_edit, _track
from app.api.schemas.catalog import DownloadStepsOut, FileEventOut, TrackFileOut, TrackFilesOut
from app.api.schemas.library import TrackSourceOut
from app.api.schemas.medialib import FileRowOut
from app.auth import current_user
from app.catalog.schemas import FileOut
from app.config import get_settings
from app.db import get_session
from app.events import bus
from app.imports import apply
from app.jobs.queue import enqueue, notify
from app.jobs.scan_schedule import enqueue_scan
from app.library import access, acoustic, trash
from app.library import files as library_files
from app.library.cards import tracks_out
from app.library.files import main_of
from app.library.owned import file_out
from app.library.tracks import has_file
from app.listen import forget
from app.models.accounts import User
from app.models.downloads import DownloadBatch, DownloadItem
from app.models.imports import Import, ImportItem
from app.models.library import Track, TrackFile, TrackFileEvent, TrashedTrack
from app.providers.base import TrackQuery
from app.schema import Schema

router = APIRouter(tags=["library"])


@router.get("/api/library/files")
async def list_files(user: User = Depends(current_user), s: AsyncSession = Depends(get_session, scope="function")) -> list[FileRowOut]:
    """«Все файлы» / «Мои файлы»: every track with a file that the asker looks after, the newest file first."""

    rows = (await s.execute(
        select(Track, func.max(TrackFile.acquired_at)).join(TrackFile, TrackFile.track_id == Track.id)
        .where(access.tracks_of(user)).group_by(Track.id).order_by(func.max(TrackFile.acquired_at).desc(), Track.id.desc())
    )).all()
    names = dict((await s.execute(select(User.id, User.nd_username))).all())
    liked, listed = await playlists.kept(s, user.id)
    drawn = await tracks_out(s, user, [t for t, _ in rows])
    out = []
    for (t, at), song in zip(rows, drawn, strict=True):
        out.append(FileRowOut(**{**song.model_dump(), "added_at": at}, added_by=names.get(t.created_by),
                              mine=t.created_by == user.id, kept=t.id in liked or t.id in listed,
                              no_album=t.album_id is None))
    return out


@router.get("/api/library/files/doubles")
async def file_doubles(user: User = Depends(current_user), s: AsyncSession = Depends(get_session, scope="function")) -> list[list[int]]:
    """The tracks that are one recording twice (told by the sound): groups of track ids, of the asker's files."""

    groups = await acoustic.doubles(s)
    if user.is_admin:
        return groups
    own = set((await s.execute(select(Track.id).where(access.tracks_of(user)))).scalars())
    return [g for g in groups if any(t in own for t in g)]


@router.get("/api/library/track-source", response_model=TrackSourceOut)
async def track_source(nd_song_id: str, user: User = Depends(current_user),
                       s: AsyncSession = Depends(get_session, scope="function")):
    f = (await s.execute(select(TrackFile).where(TrackFile.nd_song_id == nd_song_id).limit(1))).scalar_one_or_none()
    if f is None:
        raise HTTPException(404, "Трек не найден")
    return TrackSourceOut(source=f.source, source_url=f.source_url, acquired_at=f.acquired_at)


@router.get("/api/library/trash")
async def trash_list(user: User = Depends(current_user), s: AsyncSession = Depends(get_session, scope="function")) -> list[trash.TrashedOut]:
    """«Корзина»: the tracks deleted lately, whose files are still kept — anybody may bring one back."""
    return await trash.listed(s)


class TrashRestoredOut(Schema):
    ok: bool = True
    track_id: int  # the track it is again


@router.post("/api/library/trash/{trashed_id}/restore")
async def trash_restore(trashed_id: int, user: User = Depends(current_user),
                        s: AsyncSession = Depends(get_session, scope="function")) -> TrashRestoredOut:
    row = await s.get(TrashedTrack, trashed_id)
    if row is None:
        raise HTTPException(404, "В корзине такого нет")
    try:
        t = await trash.restore(s, row)
    except ValueError as e:
        raise HTTPException(410, str(e)) from e
    await _after_edit(s, user, t.album_id)
    return TrashRestoredOut(track_id=t.id)


class FindFileOut(Schema):
    download_item_id: int  # the download whose page the file is picked on


@router.post("/api/library/tracks/{track_id}/find-file")
async def find_file(track_id: int, user: User = Depends(current_user),
                    s: AsyncSession = Depends(get_session, scope="function")) -> FindFileOut:
    """A track there is nothing to play of — known by its name alone, no file: a visible download by its names. The
    user picks the file on its page (`/api/downloads/{id}`), and the file is this track's: it stays where it stands
    and plays from then on."""
    track = await s.get(Track, track_id)
    if track is None:
        raise HTTPException(404, "Хаб не знает этот трек")
    if await has_file(s, track.id):
        raise HTTPException(400, "У трека уже есть файл")
    # a transfer brought it: the transfer's row follows the download, as when the file is picked on its page
    row = (await s.execute(
        select(ImportItem, Import).join(Import, Import.id == ImportItem.import_id)
        .where(Import.user_id == user.id, ImportItem.track_id == track.id, ImportItem.match == "not_found",
               ImportItem.status.in_(("not_found", "failed")))
        .order_by(ImportItem.id.desc()).limit(1))).first()
    if row is not None:
        dl = await apply.pick(s, row[1], row[0])
    else:
        batch = DownloadBatch(user_id=user.id, origin="hub", title=f"{track.artist} — {track.title}")
        s.add(batch)
        await s.flush()
        q = TrackQuery(artist=track.artist, title=track.title, album=track.album, duration_s=track.duration_s,
                       isrc=track.isrc)
        dl = DownloadItem(batch_id=batch.id, user_id=user.id,
                          query_json={"query": q.model_dump(), "meta": {"track_id": track.id}, "requested": True,
                                      "pick_only": True})
        s.add(dl)
        await s.flush()
        await enqueue(s, "download_item", {"item_id": dl.id})
    await s.commit()
    notify()
    return FindFileOut(download_item_id=dl.id)


class KeepingListOut(Schema):
    """A list of the asker's own that keeps the track: a playlist, or «Мне нравится»."""

    id: str
    name: str
    liked: bool


class KeepingOut(Schema):
    can_delete: bool  # nobody else keeps the file
    others: int  # how many others keep it
    has_file: bool
    mine: list[KeepingListOut]  # what keeps it on the asker's own side, to take it out of there instead


@router.get("/api/library/tracks/{track_id}/keeping")
async def track_keeping(track_id: int, user: User = Depends(current_user),
                        s: AsyncSession = Depends(get_session, scope="function")) -> KeepingOut:
    """Whether the asker may delete the track's file (library/access.py): nobody else keeps it — and what keeps it
    on their own side, to take it out of there instead."""
    t = await _track(s, track_id)
    may, others, mine = await access.keeping(s, user, t.id)
    return KeepingOut(can_delete=may, others=others, has_file=await main_of(s, t.id) is not None,
                      mine=[KeepingListOut(id=str(p.id), name=p.name, liked=p.kind == "liked") for p in mine])


async def _files_out(s: AsyncSession, t: Track) -> TrackFilesOut:
    have = await library_files.of_track(s, t.id)
    events = await library_files.history(s, t.id)
    came = {e.file_id: e.download_item_id for e in events if e.kind == "added" and e.file_id and e.download_item_id}
    told = set((await s.execute(select(DownloadItem.id).where(
        DownloadItem.id.in_(set(came.values())), func.jsonb_array_length(DownloadItem.log_json) > 0))).scalars()) if came else set()
    people = dict((await s.execute(select(User.id, User.nd_username).where(
        User.id.in_({e.user_id for e in events if e.user_id})))).all()) if events else {}
    out = []
    for f in have:
        row = file_out(f)
        out.append(TrackFileOut(**row.model_dump(), id=f.id, main=f.main, name=PurePosixPath(f.path).name,
                                acquired_at=f.acquired_at, source_url=f.source_url,
                                download_id=came.get(f.id) if came.get(f.id) in told else None))
    lines = []
    for e in events:
        data = e.file or {}
        lines.append(FileEventOut(
            id=e.id, kind=e.kind, why=e.why, at=e.at, who=people.get(e.user_id), file_id=e.file_id,
            file=FileOut(source=data.get("source"), codec=data.get("codec"), bitrate_kbps=data.get("bitrate_kbps"),
                         uid=data.get("uid")),
            name=PurePosixPath(data["path"]).name if data.get("path") else None,
            can_restore=library_files.kept(e) is not None))
    return TrackFilesOut(track_id=t.id, artist=t.artist, title=t.title, files=out, events=lines,
                         trash_days=get_settings().cfg.library.trash_days)


@router.get("/api/library/tracks/{track_id}/files", response_model=TrackFilesOut)
async def track_files(track_id: int, user: User = Depends(current_user),
                      s: AsyncSession = Depends(get_session, scope="function")):
    """The track's files and their journal (`library.files`). The library is everybody's: anybody may read it."""
    return await _files_out(s, await _track(s, track_id))


@router.get("/api/library/tracks/{track_id}/files/{file_id}/steps", response_model=DownloadStepsOut)
async def file_steps(track_id: int, file_id: int, user: User = Depends(current_user),
                     s: AsyncSession = Depends(get_session, scope="function")):
    """How a file of the track came: the journal of the download that brought it."""
    item = (await s.execute(select(DownloadItem).join(TrackFileEvent, TrackFileEvent.download_item_id == DownloadItem.id)
                            .where(TrackFileEvent.track_id == track_id, TrackFileEvent.file_id == file_id,
                                   TrackFileEvent.kind == "added")
                            .order_by(TrackFileEvent.id.desc()).limit(1))).scalar_one_or_none()
    if item is None:
        raise HTTPException(404, "Журнала загрузки нет")
    return DownloadStepsOut(steps=list(item.log_json or []),
                            download_id=item.id if item.user_id == user.id and not item.hidden else None)


async def _after_files(s: AsyncSession, user: User, t: Track) -> TrackFilesOut:
    await enqueue_scan(s)
    await s.commit()
    notify()
    await forget(f"lib:{t.id}")  # what was ready to play of it was the old main file
    bus.publish(user.id, "library", {"kind": "imported", "track_id": t.id})
    return await _files_out(s, t)


@router.post("/api/library/tracks/{track_id}/files/{file_id}/main", response_model=TrackFilesOut)
async def make_file_main(track_id: int, file_id: int, user: User = Depends(current_user),
                         s: AsyncSession = Depends(get_session, scope="function")):
    """This file of the track plays from now on; the one that did stays beside it."""

    t = await _track(s, track_id)
    f = await s.get(TrackFile, file_id)
    if f is None or f.track_id != t.id:
        raise HTTPException(404, "Файла у трека уже нет")
    await library_files.make_main(s, f, why="listener", user_id=user.id)
    return await _after_files(s, user, t)


@router.post("/api/library/tracks/{track_id}/files/{file_id}/trash", response_model=TrackFilesOut)
async def trash_file(track_id: int, file_id: int, user: User = Depends(current_user),
                     s: AsyncSession = Depends(get_session, scope="function")):
    """A file kept beside the main one goes to the trash folder (it is brought back from the journal while it is
    kept there). The main one is not: another is made the main one first, or the track is deleted."""

    t = await _track(s, track_id)
    f = await s.get(TrackFile, file_id)
    if f is None or f.track_id != t.id:
        raise HTTPException(404, "Файла у трека уже нет")
    if f.main:
        raise HTTPException(409, "Это главный файл трека: сначала сделайте главным другой")
    await library_files.trash(s, f, why="listener", user_id=user.id)
    return await _after_files(s, user, t)


@router.post("/api/library/tracks/{track_id}/files/restore/{event_id}", response_model=TrackFilesOut)
async def restore_file(track_id: int, event_id: int, user: User = Depends(current_user),
                       s: AsyncSession = Depends(get_session, scope="function")):
    """A file of the track that went to the trash folder comes back as its main file."""

    t = await _track(s, track_id)
    event = await s.get(TrackFileEvent, event_id)
    if event is None or event.track_id != t.id:
        raise HTTPException(404, "Записи нет")
    try:
        await library_files.restore(s, event, why="listener", user_id=user.id)
    except library_files.FileGone as e:
        raise HTTPException(410, str(e)) from e
    return await _after_files(s, user, t)
