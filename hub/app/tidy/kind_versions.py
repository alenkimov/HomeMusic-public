"""Proposals about versions and doubles: the version a name's tail says, a version of a song, one
recording twice."""

from __future__ import annotations

from typing import Any

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.library import access, track_joins, trash, versions
from app.library.files import mains
from app.library.layout import lock_library
from app.library.recording_checks import confirmed_duplicate, duplicate_evidence
from app.library.versions import manually_separated
from app.models.accounts import User
from app.models.library import Song, SongTrack, Track, TrackApart, TrackFile
from app.models.tidy import TidyProposal
from app.tidy import twins
from app.tidy.outcome import After, Changed


async def vtail_now(s: AsyncSession, p: TidyProposal) -> dict[str, Any] | None:
    t = await s.get(Track, p.subject_id)
    return {"version": t.version} if t is not None else None


async def vtail_apply(s: AsyncSession, user: User, p: TidyProposal, after: After, skip: frozenset[str]) -> dict[str, Any]:
    t = await s.get(Track, p.subject_id)
    t.version = p.to_json["version"]
    await s.flush()
    return {}


async def vtail_revert(s: AsyncSession, user: User, p: TidyProposal, after: After) -> None:
    t = await s.get(Track, p.subject_id)
    if t is None or t.version != p.to_json["version"]:
        raise Changed("Версию трека с тех пор изменили")
    t.version = None
    await s.flush()


async def songs_together(s: AsyncSession, a: int, b: int) -> bool:
    rows = dict((await s.execute(select(SongTrack.track_id, SongTrack.song_id).where(SongTrack.track_id.in_((a, b))))).all())
    return a in rows and rows.get(a) == rows.get(b)


def version_names(track: Track, base: Track) -> dict[str, str]:
    return {"title": track.title, "line": track.artist, "of_title": base.title, "of_artist": base.artist}


async def version_now(s: AsyncSession, p: TidyProposal) -> dict[str, Any] | None:
    track = await s.get(Track, p.subject_id)
    base = await s.get(Track, p.to_json["of"])
    if track is None or base is None:
        return None
    for key, actual in version_names(track, base).items():
        if key in p.show_json and p.show_json[key] != actual:
            return None
    pair = frozenset((track.id, base.id))
    if pair in await manually_separated(s, pair):
        return None
    return {"together": await songs_together(s, base.id, track.id)}


async def version_apply(s: AsyncSession, user: User, p: TidyProposal, after: After, skip: frozenset[str]) -> dict[str, Any]:
    track, of = await s.get(Track, p.subject_id), await s.get(Track, p.to_json["of"])
    await versions.link(s, user.id, of, track)
    if p.to_json.get("label"):
        await versions.label(s, user.id, track, p.to_json["label"])
    return {}


async def version_revert(s: AsyncSession, user: User, p: TidyProposal, after: After) -> None:
    track = await s.get(Track, p.subject_id)
    if track is None or not await songs_together(s, p.to_json["of"], p.subject_id):
        raise Changed("Версии с тех пор разъединили")
    await versions.unlink(s, user.id, track)


async def version_duplicate(s: AsyncSession, user: User, p: TidyProposal, after: After) -> dict[str, Any]:
    ids = [p.subject_id, p.to_json["of"]]
    tracks = [await s.get(Track, track_id) for track_id in ids]
    files = await mains(s, ids)
    keep, gone = sorted(tracks, key=lambda t: (t.id in files, twins.better(files.get(t.id), t)), reverse=True)
    moved = None
    if member := await s.get(SongTrack, gone.id):
        song = await s.get(Song, member.song_id)
        if existing := await s.get(SongTrack, keep.id):
            if existing.song_id == song.id:
                raise Changed("Треки уже связаны как версии")
            # Both recordings have other versions. Keep their links and record which ones move for undo.
            ids_moved = list(await s.scalars(update(SongTrack).where(SongTrack.song_id == song.id, SongTrack.track_id != gone.id)
                                            .values(song_id=existing.song_id).returning(SongTrack.track_id)))
            moved = {"song_id": existing.song_id, "old_song": trash.row_of(song), "old_member": trash.row_of(member), "members": ids_moved}
            await s.delete(song)
        else:
            preferred = song.preferred_track_id == gone.id
            moved = {"song_id": member.song_id, "preferred": preferred}
            member.track_id = keep.id
            if preferred:
                song.preferred_track_id = keep.id
    joined = await _join_duplicate(s, user, gone, keep, after)
    return {"joined": joined, "duplicate_keep": keep.id, "version_moved": moved}


async def version_duplicate_revert(s: AsyncSession, user: User, p: TidyProposal, after: After) -> None:
    await lock_library(s)
    keep_id = p.undo_json["duplicate_keep"]
    moved = p.undo_json.get("version_moved")
    member = await s.get(SongTrack, keep_id) if moved else None
    if moved and (member is None or member.song_id != moved["song_id"]):
        raise Changed("Группу версий с тех пор изменили")
    old_song = moved.get("old_song") if moved else None
    if old_song is not None:
        current = set(await s.scalars(select(SongTrack.track_id).where(SongTrack.song_id == moved["song_id"],
                                                                     SongTrack.track_id.in_(moved["members"]))))
        if current != set(moved["members"]) or await s.get(Song, old_song["id"]) is not None:
            raise Changed("Группу версий с тех пор изменили")
    back = await _restore_duplicate(s, user, p, after, keep_id)
    if old_song is not None:
        song = Song(**trash.back_of(Song, old_song))
        s.add(song)
        await s.flush()
        s.add(SongTrack(**trash.back_of(SongTrack, moved["old_member"])))
        await s.execute(update(SongTrack).where(SongTrack.track_id.in_(moved["members"])).values(song_id=song.id))
    elif member is not None:
        member.track_id = back.id
        song = await s.get(Song, member.song_id)
        if moved["preferred"] and song.preferred_track_id == keep_id:
            song.preferred_track_id = back.id


def compared_files(files: dict[int, TrackFile], a: int, b: int) -> dict[str, str] | None:
    if a in files and b in files:
        return {"file_uid": files[a].uid, "keep_file_uid": files[b].uid}
    return None


async def double_now(s: AsyncSession, p: TidyProposal) -> dict[str, Any] | None:
    ids = [p.subject_id, p.to_json["keep"]]
    files = compared_files(await mains(s, ids), *ids)
    if files is None or await s.get(TrackApart, tuple(sorted(ids))) is not None or await songs_together(s, *ids):
        return None
    if p.kind == "double" and p.state == "open" and p.sure:
        evidence = await duplicate_evidence(s, *ids)
        if evidence is None or not confirmed_duplicate(evidence):
            return None
    return files


async def lock_current_comparison(s: AsyncSession, p: TidyProposal) -> None:
    await lock_library(s)
    current = await s.get(TidyProposal, p.id, populate_existing=True)
    if current is None or current.state != "open":
        raise Changed("Это предложение уже закрыто")


async def double_apply(s: AsyncSession, user: User, p: TidyProposal, after: After, skip: frozenset[str]) -> dict[str, Any]:
    """The two are one track (`tracks.join`): all of the copy that is the listener's is the kept one's, its file
    goes to the trash folder as a file of the kept one — from the kept one's «Файлы трека» it comes back."""
    gone, keep = await s.get(Track, p.subject_id), await s.get(Track, p.to_json["keep"])
    return {"joined": await _join_duplicate(s, user, gone, keep, after)}


async def _join_duplicate(s: AsyncSession, user: User, gone: Track, keep: Track, after: After) -> dict[str, Any]:
    may, _others, _mine = await access.keeping(s, user, gone.id)
    if not may:
        raise PermissionError("Этот файл хранит кто-то ещё: объединить может только администратор")
    joined = await track_joins.join(s, gone, keep, user_id=user.id)
    after.scan, after.playlists = True, set(joined["merged"]["playlists"])
    return joined


async def double_revert(s: AsyncSession, user: User, p: TidyProposal, after: After) -> None:
    await _restore_duplicate(s, user, p, after, p.to_json["keep"])


async def _restore_duplicate(s: AsyncSession, user: User, p: TidyProposal, after: After, keep_id: int) -> Track:
    joined = (p.undo_json or {}).get("joined")
    if joined is None:  # joined by the Hub before tracks were joined so: the copy is in «Корзина», brought back there
        raise Changed("Копия удалена прежней версией Хаба: верните её из «Корзины»")
    keep = await s.get(Track, keep_id)
    if keep is None:
        raise Changed("Оставленного трека уже нет")
    try:
        back, playlists = await track_joins.part(s, keep, joined, user_id=user.id)
    except track_joins.Parted as e:
        raise Changed(str(e)) from e
    after.scan, after.playlists = True, playlists
    return back
