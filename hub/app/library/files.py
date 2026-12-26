"""A track's files: which of them is the main one, and the journal of what happened to them.

A track has its files in the library (`TrackFile`): one is the main one — the one that plays, goes to the offline
copies and is the track's song in Navidrome — and the others are kept beside it (a version without the censor's
cuts picked next to the old one). Everything that changes them goes through here, and each change is written in the
track's journal (`TrackFileEvent`):

- a file comes (`added`, `added_file`: downloaded, uploaded, picked, found better) — and is the main one: what was
  the main one is kept beside it;
- a file is made the main one (`make_main`);
- a file goes to the trash folder (`trash`): its row goes, the journal keeps the file as it was and where it lies;
  the main one gone, the newest of the others is the main one;
- a file comes back from the trash folder (`restore`) as the main one — as long as the trash folder keeps it;
- the main file is replaced (`importer.replace_main`): the new one comes, and only the main one goes to the trash folder —
  the others stay. It is taken back from the journal (`restore`), as any file in the trash folder.

When the main file changes, a ♥ the listeners have on the track moves in Navidrome from the old file's song to the
new one's, once Navidrome has scanned it (`move_stars`, after each scan).
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from datetime import date, datetime
from pathlib import Path, PurePosixPath
from typing import Any

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app import audit, auth, playlists, relay
from app.config import get_settings
from app.errors import EXTERNAL_ERRORS
from app.events import bus
from app.library import access
from app.library.layout import library_abs, lock_library, move_file, remove_empty_dirs, unique_path
from app.models.accounts import User
from app.models.base import utcnow
from app.models.downloads import DownloadItem
from app.models.library import LibraryEvent, Track, TrackAudioAnalysis, TrackFile
from app.models.playlists import Playlist, PlaylistItem
from app.models.tidy import TidyProposal
from app.tidy.recheck import request

log = logging.getLogger(__name__)

# what a file is, kept in the journal: what it is brought back from
_FIELDS = ("uid", "path", "nd_song_id", "codec", "bitrate_kbps", "source", "source_url", "source_upload_date",
           "acquired_at", "locked", "warnings", "added_by")


class FileGone(ValueError):
    """The file is not there any more (taken elsewhere, purged from the trash folder)."""


def snapshot(f: TrackFile) -> dict[str, Any]:
    out = {}
    for k in _FIELDS:
        v = getattr(f, k)
        out[k] = v.isoformat() if isinstance(v, (date, datetime)) else v
    return out


async def main_of(s: AsyncSession, track_id: int) -> TrackFile | None:
    """The track's main file (None: it has no file)."""
    return (await s.execute(select(TrackFile).where(TrackFile.track_id == track_id, TrackFile.main))).scalar_one_or_none()


async def mains(s: AsyncSession, track_ids: list[int] | set[int]) -> dict[int, TrackFile]:
    """track id -> its main file, for the tracks that have one."""
    ids = list(dict.fromkeys(track_ids))
    out: dict[int, TrackFile] = {}
    for k in range(0, len(ids), 500):
        out.update((f.track_id, f) for f in (await s.execute(select(TrackFile).where(
            TrackFile.track_id.in_(ids[k:k + 500]), TrackFile.main))).scalars())
    return out


async def of_track(s: AsyncSession, track_id: int) -> list[TrackFile]:
    """The track's files: the main one first, then the newest."""
    return list((await s.execute(select(TrackFile).where(TrackFile.track_id == track_id)
                                 .order_by(TrackFile.main.desc(), TrackFile.id.desc()))).scalars())


_WHY_LABEL: dict[str, str] = {
    "download": "Загрузка",
    "upload": "Загрузка файла",
    "picked": "Выбор файла",
    "upgrade": "Автоулучшение",
    "double": "Наведение порядка",
    "missing": "Проверка диска",
    "revert": "Откат",
}


async def note(s: AsyncSession, track_id: int, kind: str, *, file: TrackFile | None = None,
               data: dict[str, Any] | None = None, why: str, user_id: int | None = None, trash_path: str | None = None,
               star_from: str | None = None, download_item_id: int | None = None) -> LibraryEvent:
    file_snap = data if data is not None else snapshot(file) if file is not None else {}
    ctx = audit.current_actor()
    actor_kind = None
    actor_label = _WHY_LABEL.get(why)
    if ctx is None:
        if user_id is not None:
            actor_kind = "user"
        elif why in ("upgrade", "double"):
            actor_kind = "rule"
        else:
            actor_kind = "system"
    event = audit.record(
        s,
        "track",
        track_id,
        category="file",
        kind=f"file.{kind}",
        meta={"file": file_snap, "why": why},
        actor_kind=actor_kind,
        actor_user_id=user_id,
        actor_label=actor_label,
        ref_type="download_item" if download_item_id is not None else None,
        ref_id=download_item_id,
        file_id=file.id if file is not None else None,
        trash_path=trash_path,
        star_from=star_from,
        download_item_id=download_item_id,
    )
    await s.flush()
    return event


async def added(s: AsyncSession, file: TrackFile, *, why: str, user_id: int | None,
                download_item_id: int | None = None, original_album: str | None = None) -> None:
    """A new file of its track (the row not written yet): written as the main one, what was the main one kept beside
    it. Called by the importer as it files it (`importer.import_file`)."""
    old = await main_of(s, file.track_id)
    if old is not None:
        old.main = False
        await s.flush()  # one main file a track: the old one is not before the new one is
    file.main = True
    s.add(file)
    await s.flush()
    data = {**snapshot(file), "original_album": original_album} if original_album else None
    await note(s, file.track_id, "added", file=file, data=data, why=why, user_id=user_id, download_item_id=download_item_id,
               star_from=old.nd_song_id if old is not None else None)
    await _check_recording(s, file.track_id)


async def make_main(s: AsyncSession, file: TrackFile, *, why: str = "listener", user_id: int | None = None) -> None:
    """This file of its track plays from now on."""
    old = await main_of(s, file.track_id)
    if old is not None and old.id == file.id:
        return
    if old is not None:
        old.main = False
        await s.flush()
    file.main = True
    await s.flush()
    await note(s, file.track_id, "main", file=file, why=why, user_id=user_id,
               star_from=old.nd_song_id if old is not None else None)
    await _check_recording(s, file.track_id)


AUDIO_PROPOSAL_KINDS = ("wrong_file", "censored_audio", "truncated_audio", "wrong_lyrics")


async def _check_recording(s: AsyncSession, track_id: int) -> None:
    main = await main_of(s, track_id)
    main_uid = main.uid if main is not None else None
    open_audio = list(await s.scalars(
        select(TidyProposal).where(
            TidyProposal.subject_type == "track",
            TidyProposal.subject_id == track_id,
            TidyProposal.state == "open",
            TidyProposal.kind.in_(AUDIO_PROPOSAL_KINDS),
        )
    ))
    dropped = False
    for prop in open_audio:
        prop_uid = (prop.was_json or {}).get("file_uid")
        if main_uid is None or prop_uid != main_uid:
            await s.delete(prop)
            dropped = True
    await s.execute(
        delete(TrackAudioAnalysis).where(
            TrackAudioAnalysis.track_id == track_id,
            ~select(TrackFile.id).where(TrackFile.uid == TrackAudioAnalysis.file_uid).exists(),
        )
    )
    if dropped:
        await s.flush()
        bus.broadcast("tidy", {"kind": "checked"})
    if main is not None:
        relay.send("vocal_wake")
    await request(s, {track_id})


def _trash_place(rel: str) -> Path:
    dest = get_settings().trash_dir / datetime.now().strftime("%Y-%m-%d") / Path(*PurePosixPath(rel).parts)
    return unique_path(dest.parent, dest.name) if dest.exists() else dest


async def trash(s: AsyncSession, file: TrackFile, *, why: str, user_id: int | None = None,
                promote: bool = True) -> LibraryEvent:
    """The file goes to the trash folder (kept there `library.trash_days`), its row with it; the journal keeps what
    it was and where it lies. The main one gone, the newest of the track's others is the main one (unless
    `promote` is False: one comes in its place)."""

    was_main, track_id, data = file.main, file.track_id, snapshot(file)
    src = library_abs(file.path)
    await lock_library(s)
    dest: Path | None = None
    if await asyncio.to_thread(src.is_file):
        dest = _trash_place(file.path)
        await asyncio.to_thread(dest.parent.mkdir, parents=True, exist_ok=True)
        await asyncio.to_thread(move_file, src, dest)

        await asyncio.to_thread(remove_empty_dirs, src.parent)
    await s.delete(file)
    await s.flush()
    event = await note(s, track_id, "trashed", data=data, why=why, user_id=user_id,
                       trash_path=str(dest.resolve()) if dest is not None else None)
    if was_main and promote:
        rest = await of_track(s, track_id)
        if rest:
            await make_main(s, rest[0], why=why, user_id=user_id)
        else:
            await _check_recording(s, track_id)
    return event


async def lost(s: AsyncSession, file: TrackFile) -> None:
    """The file is not on the disk any more (a backup brought back without it): its row goes, the journal keeps
    what it was; the main one gone, the newest of the track's others is the main one."""
    was_main, track_id, data = file.main, file.track_id, snapshot(file)
    await s.delete(file)
    await s.flush()
    await note(s, track_id, "lost", data=data, why="missing")
    if was_main:
        if rest := await of_track(s, track_id):
            await make_main(s, rest[0], why="missing")
        else:
            await _check_recording(s, track_id)


def kept(event: LibraryEvent) -> Path | None:
    """The file of a «trashed» event, while the trash folder keeps it (None: brought back, or purged)."""
    if event.kind != "file.trashed" or not event.trash_path:
        return None
    p = Path(event.trash_path)
    return p if p.is_file() else None


async def restore(s: AsyncSession, event: LibraryEvent, *, why: str = "listener", user_id: int | None = None) -> TrackFile:
    """A file of the trash folder (its «trashed» event) back into the library, beside the track's other files, as
    the main one. `FileGone`: the trash folder keeps it no more."""

    src = kept(event)
    if src is None:
        raise FileGone("Этого файла в корзине уже нет")
    track = await s.get(Track, event.entity_id)
    if track is None:
        raise FileGone("Трека уже нет")
    data = dict(event.file_data)
    main = await main_of(s, track.id)
    # where it was; else beside the main file, named as the trash folder kept it
    raw_rel = data.get("path")
    rel = raw_rel if isinstance(raw_rel, str) and raw_rel else None
    if not rel and main is not None:
        rel = (PurePosixPath(main.path).parent / src.name).as_posix()
    if not rel:
        raise FileGone("Неизвестно, куда вернуть файл: у трека нет других файлов")
    await lock_library(s)
    dest = library_abs(rel)
    if await asyncio.to_thread(dest.exists):
        dest = unique_path(dest.parent, dest.name)
    await asyncio.to_thread(dest.parent.mkdir, parents=True, exist_ok=True)
    await asyncio.to_thread(move_file, src, dest)
    raw_uid = data.get("uid")
    uid = raw_uid if isinstance(raw_uid, str) and raw_uid else None
    if not uid or (await s.execute(select(TrackFile.id).where(TrackFile.uid == uid))).first() is not None:
        uid = str(uuid.uuid4())
    acquired = data.get("acquired_at")
    uploaded = data.get("source_upload_date")
    raw_warnings = data.get("warnings")
    warnings_list = [str(w) for w in raw_warnings] if isinstance(raw_warnings, list) else []
    codec_v = data.get("codec")
    kbps_v = data.get("bitrate_kbps")
    source_v = data.get("source")
    url_v = data.get("source_url")
    added_v = data.get("added_by")
    file = TrackFile(track_id=track.id, uid=uid, path=dest.relative_to(library_abs("")).as_posix(), nd_song_id=None,
                     codec=codec_v if isinstance(codec_v, str) else None,
                     bitrate_kbps=kbps_v if isinstance(kbps_v, int) else None,
                     source=source_v if isinstance(source_v, str) else None,
                     source_url=url_v if isinstance(url_v, str) else None, locked=bool(data.get("locked")),
                     source_upload_date=date.fromisoformat(uploaded) if isinstance(uploaded, str) and uploaded else None,
                     acquired_at=datetime.fromisoformat(acquired) if isinstance(acquired, str) and acquired else utcnow(),
                     warnings=warnings_list, added_by=added_v if isinstance(added_v, int) else None, main=False)
    s.add(file)
    await s.flush()
    event.trash_path = None  # it is not there any more: brought back
    await note(s, track.id, "restored", file=file, why=why, user_id=user_id)
    await make_main(s, file, why=why, user_id=user_id)
    return file


async def history(s: AsyncSession, track_id: int) -> list[LibraryEvent]:
    """The file-lifecycle journal of the track, the latest first."""
    return list((await s.execute(
        select(LibraryEvent)
        .where(
            LibraryEvent.entity_type == "track",
            LibraryEvent.entity_id == track_id,
            LibraryEvent.category == "file",
        )
        .order_by(LibraryEvent.at.desc(), LibraryEvent.id.desc())
    )).scalars())


async def move_stars(s: AsyncSession) -> int:
    """The main files changed since Navidrome last scanned: a listener's ♥ on the track moves there from the old
    file's song to the new one's, once Navidrome has the new one (a change whose new song it has not got yet waits
    for the next scan). Returns how many changes were carried over."""
    pending = list((await s.execute(select(LibraryEvent).where(LibraryEvent.star_from.is_not(None))
                                    .order_by(LibraryEvent.id))).scalars())
    done = 0
    for event in pending:
        main = await main_of(s, event.entity_id)
        if main is None:
            event.star_from = None
            continue
        if not main.nd_song_id:
            continue  # Navidrome has not scanned it yet
        old, new = event.star_from, main.nd_song_id
        if old is None or old == new:
            event.star_from = None
            continue
        users = list((await s.execute(select(User).join(Playlist, Playlist.user_id == User.id)
                                      .join(PlaylistItem, PlaylistItem.playlist_id == Playlist.id)
                                      .where(Playlist.kind == playlists.LIKED, PlaylistItem.track_id == event.entity_id)
                                      .distinct())).scalars())
        moved = True
        for user in users:
            nd = auth.user_navidrome(user)
            try:
                await nd.star(song_ids=[new])
                await nd.unstar(song_ids=[old])
                bus.publish(user.id, "library", {"kind": "starred", "song_ids": [new]})
            except EXTERNAL_ERRORS as e:  # Navidrome away: tried again after the next scan
                moved = False
                log.warning("♥ of track %s not moved to its new file for user %s: %r", event.entity_id, user.id, e)
            finally:
                await nd.aclose()
        if moved:
            event.star_from = None
            done += 1
    await s.flush()
    return done


async def newest(s: AsyncSession, user: User) -> list[tuple[Track, datetime]]:
    """Every track with a file that the user looks after, with its newest file's time, the newest first."""
    return [(t, at) for t, at in (await s.execute(
        select(Track, func.max(TrackFile.acquired_at)).join(TrackFile, TrackFile.track_id == Track.id)
        .where(access.tracks_of(user)).group_by(Track.id).order_by(func.max(TrackFile.acquired_at).desc(), Track.id.desc())
    )).all()]


async def of_song(s: AsyncSession, nd_song_id: str) -> TrackFile | None:
    """The file Navidrome knows as this song."""
    return (await s.execute(select(TrackFile).where(TrackFile.nd_song_id == nd_song_id).limit(1))).scalar_one_or_none()


async def came_by(s: AsyncSession, track_id: int, file_id: int) -> DownloadItem | None:
    """The download that brought this file of the track."""
    return (await s.execute(
        select(DownloadItem)
        .join(LibraryEvent, LibraryEvent.download_item_id == DownloadItem.id)
        .where(
            LibraryEvent.entity_type == "track",
            LibraryEvent.entity_id == track_id,
            LibraryEvent.file_id == file_id,
            LibraryEvent.kind == "file.added",
        )
        .order_by(LibraryEvent.id.desc())
        .limit(1)
    )).scalar_one_or_none()
