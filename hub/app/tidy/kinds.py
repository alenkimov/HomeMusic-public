"""How each kind of proposal is done and taken back — with the functions a listener's own changes go through, so
the journal of edits, the files' tags and the search follow as for a change by hand.

Each kind says what its subject is now (`now`): a proposal holds while that is what it was made of (`was_json`),
and an accepted one can be taken back while the subject is what it made of it (`after`).
"""

from __future__ import annotations

import hashlib
from collections import defaultdict
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from sqlalchemy import and_, case, func, or_, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.library.files import mains
from app.models import (
    Album,
    Artist,
    ArtistApart,
    ArtistLink,
    ArtistName,
    CatalogRelease,
    Import,
    ImportItem,
    Lyrics,
    Song,
    SongTrack,
    TidyProposal,
    Track,
    TrackApart,
    TrackFile,
    User,
    utcnow,
)
from app.tidy import editions

SECTIONS = ("names", "twins", "versions", "artists", "albums", "lyrics", "imports")
TITLES = {"names": "Названия", "twins": "Двойники", "versions": "Версии и дубли", "artists": "Исполнители", "albums": "Альбомы",
          "lyrics": "Тексты", "imports": "Импорт"}

# The page's tabs: what a question is about — the artist, the album, the track, the text — whatever is to be done of
# it; and within a tab, what is to be done (`FIXES`). `section` above is something else: what may not be asked of one
# subject twice at a time (a name and a name), kept with the proposal.
TABS = ("artists", "albums", "tracks", "lyrics")
TAB_TITLES = {"artists": "Исполнители", "albums": "Альбомы", "tracks": "Треки", "lyrics": "Тексты"}
FIXES: dict[str, tuple[str, str]] = {  # kind -> (fix, its title)
    "twin": ("twins", "Двойники"),
    "artist": ("merge", "Один исполнитель"),
    "profile": ("profiles", "Пустые профили"),
    "title": ("names", "Названия"),
    "cyrillic": ("names", "Названия"),
    "album_edition": ("editions", "Издания и синглы"),
    "version": ("versions", "Версии"),
    "vtail": ("versions", "Версии"),
    "double": ("doubles", "Дубли"),
    "listen": ("doubles", "Дубли"),
    "import_match": ("imports", "Импорт"),
    "lyrics": ("lines", "Лишние строки"),
    "uncensor": ("censored", "Цензура"),
}
FIX_TITLES = dict(FIXES.values())


def tab_of(kind: str, subject_type: str) -> str:
    if kind in ("lyrics", "uncensor"):
        return "lyrics"
    return {"artist": "artists", "album": "albums", "release": "albums"}.get(subject_type, "tracks")


def tab_column() -> Any:
    """`tab_of` in SQL."""
    p = TidyProposal
    return case((p.kind.in_(("lyrics", "uncensor")), "lyrics"), (p.subject_type == "artist", "artists"),
                (p.subject_type.in_(("album", "release")), "albums"), else_="tracks")


def fix_column() -> Any:
    """`FIXES` in SQL: the fix of a proposal's kind."""
    by_fix: dict[str, list[str]] = defaultdict(list)
    for kind, (fix, _) in FIXES.items():
        by_fix[fix].append(kind)
    return case(*((TidyProposal.kind.in_(kinds), fix) for fix, kinds in by_fix.items()), else_=TidyProposal.kind)


class Changed(ValueError):
    """The subject is not what the proposal is about any more (somebody changed it, or it is gone)."""


class NeedsReview(ValueError):
    """An open proposal no longer qualifies for automatic application."""


# ---------------------------------------------------------------- what is done after (jobs, the player's apps)


@dataclass
class After:
    """What has to follow a change once it is committed: the library written in an artist's name, a scan of the
    files for Navidrome, the playlists mirrored."""

    rewrite: set[int]
    scan: bool = False
    playlists: set[int] | None = None

    async def queue(self, s: AsyncSession, user: User | None) -> None:
        from app.jobs.downloads import enqueue_scan
        from app.jobs.queue import enqueue
        from app.playlists_mirror import enqueue_mirror

        for artist_id in sorted(self.rewrite):
            await enqueue(s, "artist_rewrite", {"artist_id": artist_id, "user_id": user.id if user else None})
        for playlist_id in sorted(self.playlists or ()):
            await enqueue_mirror(s, playlist_id)
        if self.scan:
            await enqueue_scan(s)


def text_lines(row: Lyrics | None) -> list[str]:
    """A text as the lines a proposal names by their places: the timed lines, else the plain text's."""
    if row is None:
        return []
    if row.lines_json:
        return [ln.get("text", "") for ln in row.lines_json]
    return (row.plain or "").split("\n")


def text_hash(row: Lyrics | None) -> str | None:
    if row is None or row.kind == "none":
        return None
    return hashlib.sha1("\n".join(text_lines(row)).encode()).hexdigest()[:16]


# ---------------------------------------------------------------- names: a track, an album, an artist


async def _named(s: AsyncSession, subject_type: str, subject_id: int) -> Track | Album | Artist | None:
    model = {"track": Track, "album": Album, "artist": Artist}[subject_type]
    obj = await s.get(model, subject_id)
    if isinstance(obj, Artist) and obj.merged_into_id is not None:
        return None
    return obj


def _name_of(obj: Track | Album | Artist) -> str:
    return obj.name if isinstance(obj, Artist) else obj.title


async def _name_now(s: AsyncSession, p: TidyProposal) -> dict[str, Any] | None:
    obj = await _named(s, p.subject_type, p.subject_id)
    return {"name": _name_of(obj)} if obj is not None else None


async def _rename(s: AsyncSession, user: User, subject_type: str, obj: Any, name: str, after: After,
                  *, dropping: int | None = None, joined: dict[str, Any] | None = None) -> int | None:
    """Give the subject the name, as the form of its names does. An artist's new name is one of their spellings
    (made, if it is not: returned, so that a take-back forgets it), their music is then written in it.

    A name another artist holds is theirs — unless they are only a catalog's record of no music of their own here
    («Игорь Скляр» of Deezer beside «Igor Sklyar» of Spotify, both one person, the look-through never comparing a
    record with no music): such a record joins this artist (`joined` is told what a take-back parts)."""
    from app.library import artists, edits

    if subject_type == "track":
        await edits.update_track(s, user, obj, title=name)
        after.scan = True
        return None
    if subject_type == "album":
        await edits.update_album(s, user, obj, title=name)
        after.scan = True
        return None
    row = (await s.execute(select(ArtistName).where(ArtistName.key == artists.key(name)))).scalar_one_or_none()
    added = None
    if row is None:
        row = await artists.add_name(s, user.id, obj, name)
        added = row.id
    elif row.artist_id != obj.id:
        holder = await s.get(Artist, row.artist_id)
        if holder is None or await _has_music(s, holder.id) or joined is None:
            raise Changed(f"«{name}» — имя другого исполнителя, у которого своя музыка. Если это один человек, "
                          "объедините их на странице исполнителя: «⋯» → «Имена» → добавить имя → «Это он»")
        from app.tidy.scan import _apart_in_a_catalog

        if await _apart_in_a_catalog(s, [(obj.id, holder.id)]):
            raise Changed(f"«{name}» — другой профиль того же каталога: возможно, тёзка. Решите на странице исполнителя")
        joined.update({"artist_id": holder.id, "undo": await artists.merge(s, user.id, obj, holder)})
    await artists.set_main(s, user.id, obj, row.id)
    if dropping:
        await artists.drop_name(s, user.id, obj, dropping)
    after.rewrite.add(obj.id)
    return added


async def _has_music(s: AsyncSession, artist_id: int) -> bool:
    from app.models import AlbumArtist, TrackArtist

    return bool(await s.scalar(select(TrackArtist.track_id).where(TrackArtist.artist_id == artist_id).limit(1))
                or await s.scalar(select(AlbumArtist.album_id).where(AlbumArtist.artist_id == artist_id).limit(1)))


async def _name_apply(s: AsyncSession, user: User, p: TidyProposal, after: After, skip: frozenset[str]) -> dict[str, Any]:
    obj = await _named(s, p.subject_type, p.subject_id)
    joined: dict[str, Any] = {}
    added = await _rename(s, user, p.subject_type, obj, p.to_json["name"], after, joined=joined)
    return {"added_name": added, **({"joined": joined} if joined else {})}


async def _name_revert(s: AsyncSession, user: User, p: TidyProposal, after: After) -> None:
    from app.library import artists

    obj = await _named(s, p.subject_type, p.subject_id)
    if obj is None or _name_of(obj) != p.to_json["name"]:
        raise Changed("Название с тех пор изменили")
    undo = p.undo_json or {}
    holder = None
    if joined := undo.get("joined"):
        holder = await s.get(Artist, joined["artist_id"])
        if holder is None or holder.merged_into_id != obj.id:
            raise Changed("Исполнителей с тех пор разъединили или объединили с другими")
    await _rename(s, user, p.subject_type, obj, p.was_json["name"], after, dropping=undo.get("added_name"))
    if holder is not None:  # the record of no music that came with the name goes back to its own, with its name
        await artists.unmerge(s, user.id, obj, holder, joined["undo"])
        after.rewrite.add(holder.id)


# ---------------------------------------------------------------- the version a name's tail says


async def _vtail_now(s: AsyncSession, p: TidyProposal) -> dict[str, Any] | None:
    t = await s.get(Track, p.subject_id)
    return {"version": t.version} if t is not None else None


async def _vtail_apply(s: AsyncSession, user: User, p: TidyProposal, after: After, skip: frozenset[str]) -> dict[str, Any]:
    t = await s.get(Track, p.subject_id)
    t.version = p.to_json["version"]
    await s.flush()
    return {}


async def _vtail_revert(s: AsyncSession, user: User, p: TidyProposal, after: After) -> None:
    t = await s.get(Track, p.subject_id)
    if t is None or t.version != p.to_json["version"]:
        raise Changed("Версию трека с тех пор изменили")
    t.version = None
    await s.flush()


# ---------------------------------------------------------------- a version of a song


async def _together(s: AsyncSession, a: int, b: int) -> bool:
    rows = dict((await s.execute(select(SongTrack.track_id, SongTrack.song_id).where(SongTrack.track_id.in_((a, b))))).all())
    return a in rows and rows.get(a) == rows.get(b)


def _version_names(track: Track, base: Track) -> dict[str, str]:
    return {"title": track.title, "line": track.artist, "of_title": base.title, "of_artist": base.artist}


async def _version_now(s: AsyncSession, p: TidyProposal) -> dict[str, Any] | None:
    from app.library.versions import manually_separated

    track = await s.get(Track, p.subject_id)
    base = await s.get(Track, p.to_json["of"])
    if track is None or base is None:
        return None
    for key, actual in _version_names(track, base).items():
        if key in p.show_json and p.show_json[key] != actual:
            return None
    pair = frozenset((track.id, base.id))
    if pair in await manually_separated(s, pair):
        return None
    return {"together": await _together(s, base.id, track.id)}


async def _version_apply(s: AsyncSession, user: User, p: TidyProposal, after: After, skip: frozenset[str]) -> dict[str, Any]:
    from app.library import versions

    track, of = await s.get(Track, p.subject_id), await s.get(Track, p.to_json["of"])
    await versions.link(s, user.id, of, track)
    if p.to_json.get("label"):
        await versions.label(s, user.id, track, p.to_json["label"])
    return {}


async def _version_revert(s: AsyncSession, user: User, p: TidyProposal, after: After) -> None:
    from app.library import versions

    track = await s.get(Track, p.subject_id)
    if track is None or not await _together(s, p.to_json["of"], p.subject_id):
        raise Changed("Версии с тех пор разъединили")
    await versions.unlink(s, user.id, track)


async def _version_duplicate(s: AsyncSession, user: User, p: TidyProposal, after: After) -> dict[str, Any]:
    from app.library import trash
    from app.tidy import twins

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


async def _version_duplicate_revert(s: AsyncSession, user: User, p: TidyProposal, after: After) -> None:
    from app.library import trash
    from app.library.importer import lock_library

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


# ---------------------------------------------------------------- one recording twice


def compared_files(files: dict[int, TrackFile], a: int, b: int) -> dict[str, str] | None:
    if a in files and b in files:
        return {"file_uid": files[a].uid, "keep_file_uid": files[b].uid}
    return None


async def _double_now(s: AsyncSession, p: TidyProposal) -> dict[str, Any] | None:
    ids = [p.subject_id, p.to_json["keep"]]
    files = compared_files(await mains(s, ids), *ids)
    if files is None or await s.get(TrackApart, tuple(sorted(ids))) is not None or await _together(s, *ids):
        return None
    if p.kind == "double" and p.state == "open" and p.sure:
        from app.library.recording_checks import confirmed_duplicate, duplicate_evidence

        evidence = await duplicate_evidence(s, *ids)
        if evidence is None or not confirmed_duplicate(evidence):
            return None
    return files


async def _lock_current_comparison(s: AsyncSession, p: TidyProposal) -> None:
    from app.library.importer import lock_library

    await lock_library(s)
    current = await s.get(TidyProposal, p.id, populate_existing=True)
    if current is None or current.state != "open":
        raise Changed("Это предложение уже закрыто")


async def _double_apply(s: AsyncSession, user: User, p: TidyProposal, after: After, skip: frozenset[str]) -> dict[str, Any]:
    """The two are one track (`tracks.join`): all of the copy that is the listener's is the kept one's, its file
    goes to the trash folder as a file of the kept one — from the kept one's «Файлы трека» it comes back."""
    gone, keep = await s.get(Track, p.subject_id), await s.get(Track, p.to_json["keep"])
    return {"joined": await _join_duplicate(s, user, gone, keep, after)}


async def _join_duplicate(s: AsyncSession, user: User, gone: Track, keep: Track, after: After) -> dict[str, Any]:
    from app.library import access
    from app.library import tracks as registry

    may, _others, _mine = await access.keeping(s, user, gone.id)
    if not may:
        raise PermissionError("Этот файл хранит кто-то ещё: объединить может только администратор")
    joined = await registry.join(s, gone, keep, user_id=user.id)
    after.scan, after.playlists = True, set(joined["merged"]["playlists"])
    return joined


async def _double_revert(s: AsyncSession, user: User, p: TidyProposal, after: After) -> None:
    await _restore_duplicate(s, user, p, after, p.to_json["keep"])


async def _restore_duplicate(s: AsyncSession, user: User, p: TidyProposal, after: After, keep_id: int) -> Track:
    from app.library import tracks as registry

    joined = (p.undo_json or {}).get("joined")
    if joined is None:  # joined by the Hub before tracks were joined so: the copy is in «Корзина», brought back there
        raise Changed("Копия удалена прежней версией Хаба: верните её из «Корзины»")
    keep = await s.get(Track, keep_id)
    if keep is None:
        raise Changed("Оставленного трека уже нет")
    try:
        back, playlists = await registry.part(s, keep, joined, user_id=user.id)
    except registry.Parted as e:
        raise Changed(str(e)) from e
    after.scan, after.playlists = True, playlists
    return back


# ---------------------------------------------------------------- two artists who are one


async def _artist_now(s: AsyncSession, p: TidyProposal) -> dict[str, Any] | None:
    """Two artists still apart — not joined, nor said to be two projects of one person or two people (the window
    of the artist answers the same question: «Это он», «Его проект», «Это другой»)."""
    from app.models import ArtistApart, ArtistLink

    other, into = await s.get(Artist, p.subject_id), await s.get(Artist, p.to_json["into"])
    if other is None or into is None or other.merged_into_id is not None or into.merged_into_id is not None:
        return None
    low, high = sorted((other.id, into.id))
    for model in (ArtistLink, ArtistApart):
        if await s.get(model, (low, high)) is not None:
            return None
    return {"apart": True}


async def _artist_apply(s: AsyncSession, user: User, p: TidyProposal, after: After, skip: frozenset[str]) -> dict[str, Any]:
    from app.library import artists

    other, into = await s.get(Artist, p.subject_id), await s.get(Artist, p.to_json["into"])
    was = await artists.merge(s, user.id, into, other)
    after.rewrite.add(into.id)
    return was


async def _artist_revert(s: AsyncSession, user: User, p: TidyProposal, after: After) -> None:
    from app.library import artists

    other, into = await s.get(Artist, p.subject_id), await s.get(Artist, p.to_json["into"])
    if (p.undo_json or {}).get("project"):  # «Это его проект»: the two are not projects of one person any more
        if other is None or into is None:
            raise Changed("Одного из исполнителей уже нет")
        await artists.link(s, user.id, into, other, on=False)
        return
    if other is None or into is None or other.merged_into_id != into.id:
        raise Changed("Исполнителей с тех пор разъединили или объединили с другими")
    try:
        await artists.unmerge(s, user.id, into, other, p.undo_json or {})
    except ValueError as e:
        raise Changed(str(e)) from e
    after.rewrite |= {into.id, other.id}


# ---------------------------------------------------------------- a catalog's empty page tied to an artist


async def _profile_now(s: AsyncSession, p: TidyProposal) -> dict[str, Any] | None:
    """The record is still the artist's."""
    from app.models import ArtistRef

    row = await s.get(ArtistRef, p.was_json["tied"])
    return {"tied": row.ref} if row is not None and row.artist_id == p.subject_id else None


async def _profile_apply(s: AsyncSession, user: User, p: TidyProposal, after: After, skip: frozenset[str]) -> dict[str, Any]:
    """Untie the empty page: it is no longer the artist's, nor asked for with their page."""
    from app import artist_pages
    from app.models import ArtistRef

    row = await s.get(ArtistRef, p.was_json["tied"])
    was = {"artist_id": row.artist_id, "tied_at": row.tied_at.isoformat(), "page": row.page_json}
    await s.delete(row)
    await s.flush()
    await artist_pages.drop(p.subject_id)
    return was


async def _profile_revert(s: AsyncSession, user: User, p: TidyProposal, after: After) -> None:
    from datetime import datetime

    from app import artist_pages
    from app.models import ArtistRef

    ref, undo = p.was_json["tied"], p.undo_json or {}
    if await s.get(ArtistRef, ref) is not None:
        raise Changed("Эту страницу каталога с тех пор привязали к исполнителю")
    if await s.get(Artist, p.subject_id) is None:
        raise Changed("Исполнителя уже нет")
    s.add(ArtistRef(ref=ref, artist_id=p.subject_id, page_json=undo.get("page"),
                    tied_at=datetime.fromisoformat(undo["tied_at"]) if undo.get("tied_at") else utcnow()))
    await s.flush()
    await artist_pages.drop(p.subject_id)


# ---------------------------------------------------------------- one person under two names, with their music


async def _twin_steps(s: AsyncSession, p: TidyProposal) -> dict[str, Any]:
    from app.library import acoustic
    from app.tidy import twins

    return await twins.plan(s, p.subject_id, p.to_json["into"], await acoustic.main_file_pairs())


async def _twin_apply(s: AsyncSession, user: User, p: TidyProposal, after: After, skip: frozenset[str]) -> dict[str, Any]:
    """The case joined (`twins.apply`), what the listener did not leave out: the artist, the albums, the tracks."""
    from app.library import access
    from app.tidy import twins

    other, into = await s.get(Artist, p.subject_id), await s.get(Artist, p.to_json["into"])
    steps = await _twin_steps(s, p)
    for step in steps["tracks"]:
        if f"track:{step['gone']}" not in skip and not (await access.keeping(s, user, step["gone"]))[0]:
            raise PermissionError("Один из файлов хранит кто-то ещё: объединить может только администратор")
    undo = await twins.apply(s, user.id, other, into, steps, skip)
    after.rewrite.add(into.id)
    after.scan = bool(undo["albums"] or undo["tracks"])
    after.playlists = {i for step in undo["tracks"] for i in step["joined"]["merged"]["playlists"]}
    return undo


async def _twin_revert(s: AsyncSession, user: User, p: TidyProposal, after: After) -> None:
    from app.library import tracks as registry
    from app.tidy import twins

    other, into = await s.get(Artist, p.subject_id), await s.get(Artist, p.to_json["into"])
    undo = p.undo_json or {}
    if other is None or into is None:
        raise Changed("Одного из исполнителей уже нет")
    if undo.get("project"):  # «Его проект»: not one person, two projects of one — apart again
        from app.library import artists

        await artists.link(s, user.id, into, other, on=False)
        return
    if undo.get("artist") is not None and other.merged_into_id != into.id:
        raise Changed("Исполнителей с тех пор разъединили или объединили с другими")
    try:
        after.playlists = await twins.revert(s, user.id, other, into, undo)
    except (registry.Parted, ValueError) as e:
        raise Changed(str(e)) from e
    after.rewrite |= {into.id, other.id}
    after.scan = bool(undo.get("albums") or undo.get("tracks"))


# ---------------------------------------------------------------- the lines of a text that are not the song


async def lyrics_state(s: AsyncSession, track: Track, row: Lyrics, file: TrackFile | None) -> dict[str, Any]:
    from app.library.versions import label_of

    return {"text": text_hash(row), "variant_id": row.variant_id, "recording": {
        "ref": track.ref, "isrc": track.isrc, "artist": track.artist, "title": track.title,
        "version": await label_of(s, track.id) or track.version, "explicit": track.explicit, "duration": track.duration_s,
        "file_uid": file.uid if file else None,
    }}


def recording_peer():
    return func.coalesce(TidyProposal.to_json["of"].as_integer(), TidyProposal.to_json["keep"].as_integer())


RECORDING_KINDS = ("version", "vtail", "double", "listen")


async def lyrics_waiting(s: AsyncSession, track_ids: set[int] | None = None, *, comparison_only: bool = False) -> set[int]:
    peer = recording_peer()
    query = select(TidyProposal.subject_id, peer).where(
        TidyProposal.state == "open", TidyProposal.kind.in_(("double", "listen") if comparison_only else RECORDING_KINDS),
    )
    if track_ids is not None:
        query = query.where(or_(TidyProposal.subject_id.in_(track_ids), peer.in_(track_ids)))
    return {i for row in await s.execute(query) for i in row if i is not None}


def waiting_for_fingerprint():
    return TrackFile.main.is_(True) & TrackFile.chroma.is_(None)


async def _lyrics_now(s: AsyncSession, p: TidyProposal) -> dict[str, Any] | None:
    track, row = await s.get(Track, p.subject_id), await s.get(Lyrics, p.subject_id)
    if track is None or row is None or row.kind == "none" or await lyrics_waiting(s, {p.subject_id}):
        return None
    if await s.scalar(select(TrackFile.id).where(TrackFile.track_id == track.id, waiting_for_fingerprint())):
        return None
    return await lyrics_state(s, track, row, (await mains(s, {track.id})).get(track.id))


def _unmasked(line: dict[str, Any], words: list[str]) -> dict[str, Any]:
    """A timed line with its hidden words put in: the line's text, and the timed words each mask is in."""
    from app.tidy import rules

    out = {**line, "text": rules.put_words(line.get("text", ""), words)}
    if line.get("words"):
        left = list(words)
        timed = []
        for w in line["words"]:
            n = len(rules.masks(w.get("text", "")))
            timed.append({**w, "text": rules.put_words(w.get("text", ""), left[:n])} if n else w)
            left = left[n:]
        out["words"] = timed
    return out


async def _lyrics_apply(s: AsyncSession, user: User, p: TidyProposal, after: After, skip: frozenset[str]) -> dict[str, Any]:
    """Drop the lines that are not the song (`drop`), put the words a censored line hides back (`replace`: the
    line's place -> its words in order)."""
    from app.lyrics import archive, parse
    from app.lyrics.service import _retag
    from app.tidy import rules

    row = await s.get_one(Lyrics, p.subject_id, with_for_update=True, populate_existing=True)
    if not await holds(s, p):
        raise Changed("Текст с тех пор изменили")
    base = await archive.selected(s, row)
    drop = set(p.to_json.get("drop") or [])
    replace = {int(k): v for k, v in (p.to_json.get("replace") or {}).items()}
    lines = plain = None
    if row.lines_json:
        lines = [_unmasked(ln, replace[i]) if i in replace else ln
                 for i, ln in enumerate(row.lines_json) if i not in drop]
    else:
        plain = "\n".join(rules.put_words(ln, replace[i]) if i in replace else ln
                          for i, ln in enumerate((row.plain or "").split("\n")) if i not in drop)
    kind = parse.kind_of(lines, plain)
    if kind == "none":
        raise ValueError("Правка убирает весь текст")
    derived = await archive.keep(
        s, row.track_id, archive.HUB_SOURCE, kind, lines, plain, parent_id=base.id,
        details={"proposal_id": p.id, "kind": p.kind, "by": p.by, "patch": p.to_json,
                 "coverage": p.show_json.get("coverage"), "evidence": p.show_json.get("evidence", [])},
    )
    undo = {"variant_id": base.id, "after_variant_id": derived.id, "pinned": row.pinned, "offset_ms": row.offset_ms}
    archive.activate(row, derived)
    row.pinned = True  # put right by hand: the lyrics' search leaves it as it is
    await s.flush()
    await _retag(s, row.track_id)
    return undo


async def _lyrics_revert(s: AsyncSession, user: User, p: TidyProposal, after: After) -> None:
    from app.lyrics import archive, parse
    from app.lyrics.service import _retag
    from app.models import LyricsVariant

    row = await s.get(Lyrics, p.subject_id, with_for_update=True, populate_existing=True)
    undo = p.undo_json or {}
    if row is None or text_hash(row) != undo.get("after"):
        raise Changed("Текст с тех пор изменили")
    if "after_variant_id" in undo and row.variant_id != undo["after_variant_id"]:
        raise Changed("Выбран другой текст")
    current = await archive.selected(s, row)
    previous_id = undo.get("variant_id")
    if not previous_id and current and (current.details or {}).get("proposal_id") == p.id:
        previous_id = current.parent_id
    previous = await s.get(LyricsVariant, previous_id) if previous_id else None
    if previous is None:
        lines, plain = undo.get("lines"), undo.get("plain")
        if parse.kind_of(lines, plain) == "none":
            raise Changed("Исходный текст больше недоступен")
        previous = await archive.keep(s, row.track_id, row.source or "library", parse.kind_of(lines, plain), lines, plain)
    archive.activate(row, previous)
    row.pinned = bool(undo.get("pinned"))
    row.offset_ms = undo.get("offset_ms", row.offset_ms)
    await s.flush()
    await _retag(s, row.track_id)


# ---------------------------------------------------------------- the kinds


# ---------------------------------------------------------------- a transfer's match to look over


async def _import_now(s: AsyncSession, p: TidyProposal) -> dict[str, Any] | None:
    """The song of a listener's transfer (a playlist, the likes of Spotify, Yandex, VK) was matched with this track
    probably, not surely: still so, and not looked over."""
    from app.imports import review

    item_id = int(p.was_json.get("item") or 0)
    row = (await s.execute(review.pending().where(ImportItem.id == item_id))).first()
    if row is None or row[0].track_id != p.subject_id:
        return None
    return {"item": item_id, "probable": True}


async def _import_apply(s: AsyncSession, user: User, p: TidyProposal, after: After, skip: frozenset[str]) -> dict[str, Any]:
    """«Совпадает»: the match is the song — for every transfer of the listener that has it from the same service."""
    from app.imports import review

    marked = await review.acknowledge(s, p.user_id or user.id, int(p.was_json["item"]), track_id=p.subject_id)
    if not marked:
        raise Changed("Это совпадение уже проверили")
    return {"items": marked}


async def _import_revert(s: AsyncSession, user: User, p: TidyProposal, after: After) -> None:
    from app.imports import review

    await review.unacknowledge(s, [int(i) for i in (p.undo_json or {}).get("items") or []])


async def offer_imports(s: AsyncSession, user_id: int) -> int:
    """The matches of the listener's transfers to look over, as proposals of theirs (`import_match`): asked as their
    lists of «Наведение порядка» open, so a transfer's doubt is there at once. One question a track (a song in
    several playlists of a transfer is one); one asked and answered is not asked again."""
    from app.imports import review

    rows = (await s.execute(review.pending().where(Import.user_id == user_id).order_by(ImportItem.id))).all()
    if not rows:
        return 0
    have = set((await s.execute(select(TidyProposal.subject_id).where(
        TidyProposal.kind == "import_match", TidyProposal.user_id == user_id, TidyProposal.state == "open",
        _current_import_match()))).scalars())
    n = 0
    for item, source, _ in rows:
        if item.track_id in have:
            continue
        have.add(item.track_id)
        raw = item.raw_json or {}
        n += await offer(s, kind="import_match", subject_type="track", subject_id=item.track_id,
                         was={"item": item.id, "probable": True}, to={"item": item.id},
                         show={"source": source, "title": raw.get("title") or "", "artist": raw.get("artist") or "",
                               "duration_s": raw.get("duration_s"), "cover": raw.get("cover_url"), "item_id": item.id},
                         by="rule", sure=False, why="Импорт нашёл похожий трек, но не уверен, что это та же песня",
                         user_id=user_id)
    return n


@dataclass(frozen=True)
class Kind:
    section: str
    now: Callable[[AsyncSession, TidyProposal], Awaitable[dict[str, Any] | None]]
    apply: Callable[[AsyncSession, User, TidyProposal, After, frozenset[str]], Awaitable[dict[str, Any]]]
    revert: Callable[[AsyncSession, User, TidyProposal, After], Awaitable[None]]


KINDS: dict[str, Kind] = {
    "album_edition": Kind("albums", editions.now, editions.apply, editions.revert),
    "title": Kind("names", _name_now, _name_apply, _name_revert),  # a note in the name, by rule
    "cyrillic": Kind("names", _name_now, _name_apply, _name_revert),  # a Russian name in Latin letters, by the AI
    "version": Kind("versions", _version_now, _version_apply, _version_revert),
    "vtail": Kind("versions", _vtail_now, _vtail_apply, _vtail_revert),  # a name's tail with no word of a version
    "double": Kind("versions", _double_now, _double_apply, _double_revert),
    # perhaps one recording (a remaster, another master): a person listens; «one» is joined as a double is
    "listen": Kind("versions", _double_now, _double_apply, _double_revert),
    "artist": Kind("artists", _artist_now, _artist_apply, _artist_revert),
    "twin": Kind("twins", _artist_now, _twin_apply, _twin_revert),  # one person under two names, with their music
    "profile": Kind("artists", _profile_now, _profile_apply, _profile_revert),  # a catalog's empty page untied
    "lyrics": Kind("lyrics", _lyrics_now, _lyrics_apply, _lyrics_revert),  # lines that are not the song
    "uncensor": Kind("lyrics", _lyrics_now, _lyrics_apply, _lyrics_revert),  # words hidden by censorship
    "import_match": Kind("imports", _import_now, _import_apply, _import_revert),  # a transfer's probable match
}


async def holds(s: AsyncSession, p: TidyProposal) -> bool:
    """The subject is still what the proposal was made of."""
    return await KINDS[p.kind].now(s, p) == p.was_json


async def accept(s: AsyncSession, user: User, p: TidyProposal, skip: frozenset[str] = frozenset(), *,
                 duplicate: bool = False, automatic: bool = False) -> After:
    """Do what the proposal says — of a case of several steps, all but the `skip`ped ones (`twins.apply`).
    `Changed`: the subject is not what it was made of (the proposal is gone then)."""
    if duplicate and p.kind != "version":
        raise ValueError("Так можно ответить только на предложение о версиях")
    if p.state != "open":
        raise Changed("Это предложение уже решено")
    if p.subject_type == "track" and p.kind in (*RECORDING_KINDS, "title", "cyrillic", "lyrics", "uncensor"):
        await _lock_current_comparison(s, p)
    if p.kind == "album_edition":
        from app.catalog.registry import lock_editions
        from app.library.importer import lock_library

        await lock_library(s)
        await lock_editions(s)
        if not await s.get(TidyProposal, p.id, with_for_update=True, populate_existing=True) or p.state != "open":
            raise Changed("Это предложение уже решено")
    after = After(rewrite=set())
    if p.kind == "album_edition" and automatic:
        if not await editions.still_confirmed(s, p):
            raise NeedsReview("Нужна повторная проверка связи релиза с альбомом")
        undo = await editions.apply(s, user, p, after, skip, automatic=True)
    elif not await holds(s, p):
        await s.delete(p)
        await s.flush()
        raise Changed("С тех пор это уже изменили — предложение снято")
    else:
        undo = await _version_duplicate(s, user, p, after) if duplicate else await KINDS[p.kind].apply(s, user, p, after, skip)
    if p.kind in ("lyrics", "uncensor"):
        undo["after"] = text_hash(await s.get(Lyrics, p.subject_id))
    p.undo_json, p.state, p.decided_at, p.decided_by = undo, "accepted", utcnow(), user.id
    await s.flush()
    return after


async def reject(s: AsyncSession, user: User, p: TidyProposal) -> None:
    """«Отклонить». Of two artists it is «Это другой»: they are not offered to be joined again — here, nor in the
    window of either of them (`artists.apart`). Of two tracks (a double, a pair to listen to) it is «Разные»: two
    recordings, not offered again whichever of them would stay (`TrackApart`). A version rejected as another song
    also stays separate in future version searches."""
    if p.kind == "album_edition" and not await s.get(TidyProposal, p.id, with_for_update=True, populate_existing=True):
        raise Changed("Предложение уже снято")
    if p.state != "open":
        raise Changed("Это предложение уже решено")
    if p.kind in ("artist", "twin"):
        from app.library import artists

        other, into = await s.get(Artist, p.subject_id), await s.get(Artist, p.to_json["into"])
        if other is not None and into is not None:
            await artists.apart(s, into, other)
    elif p.kind == "import_match":
        from app.imports import review

        target = await review.separate(s, user.id, int(p.was_json["item"]), p.subject_id)
        if target is None:
            raise Changed("Это совпадение уже проверили")
        p.show_json = {**p.show_json, "separated_track_id": target}
    elif p.kind in ("double", "listen", "version"):
        await _lock_current_comparison(s, p)
        if not await holds(s, p):
            await s.delete(p)
            raise Changed("Данные уже изменились — сравнение закрыто")
        other = p.to_json["of" if p.kind == "version" else "keep"]
        low, high = sorted((p.subject_id, int(other)))
        added = await s.scalar(insert(TrackApart).values(low_id=low, high_id=high).on_conflict_do_nothing().returning(TrackApart.low_id))
        if p.kind == "version":
            p.undo_json = {"different_song": True, "apart_added": added is not None}
    p.state, p.decided_at, p.decided_by = "rejected", utcnow(), user.id
    await s.flush()


async def project(s: AsyncSession, user: User, p: TidyProposal) -> None:
    """«Это его проект» of two artists: not one artist — two projects of one person, each named on the other's page
    (`artists.link`). Taken back (`revert`), they are apart again."""
    from app.library import artists

    if p.kind not in ("artist", "twin"):
        raise ValueError("Так можно ответить только про исполнителей")
    if p.state != "open":
        raise Changed("Это предложение уже решено")
    if not await holds(s, p):
        await s.delete(p)
        await s.flush()
        raise Changed("С тех пор это уже изменили — предложение снято")
    other, into = await s.get(Artist, p.subject_id), await s.get(Artist, p.to_json["into"])
    await artists.link(s, user.id, into, other)
    p.undo_json, p.state, p.decided_at, p.decided_by = {"project": True}, "accepted", utcnow(), user.id
    await s.flush()


async def _unreject(s: AsyncSession, p: TidyProposal) -> None:
    """A rejection of two artists or two tracks taken back: they may be offered to be joined again (`reject`)."""
    from sqlalchemy import delete

    from app.models import ArtistApart

    if p.kind == "import_match" and p.show_json.get("separated_track_id"):
        raise Changed("Записи уже разделены")
    if p.kind in ("artist", "twin"):
        low, high = sorted((p.subject_id, int(p.to_json["into"])))
        await s.execute(delete(ArtistApart).where(ArtistApart.low_id == low, ArtistApart.high_id == high))
    elif p.kind in ("double", "listen") or (p.kind == "version" and (p.undo_json or {}).get("apart_added")):
        low, high = sorted((p.subject_id, int(p.to_json["of" if p.kind == "version" else "keep"])))
        await s.execute(delete(TrackApart).where(TrackApart.low_id == low, TrackApart.high_id == high))


async def reopen(s: AsyncSession, p: TidyProposal) -> None:
    """A rejection taken back: the proposal is open again."""
    if p.state != "rejected":
        raise Changed("Это предложение не отклонено")
    if p.kind == "version" and not await holds(s, p):
        from app.library.versions import manually_separated
        from app.tidy import rules

        track = await s.get(Track, p.subject_id)
        base = await s.get(Track, p.to_json["of"])
        if track is None or base is None or await _together(s, base.id, track.id):
            raise Changed("Эти записи с тех пор изменились")
        pair = frozenset((track.id, base.id))
        if pair in await manually_separated(s, pair):
            raise Changed("Эти записи разъединили вручную")
        version = rules.version_of(track.title)
        label = version.label if version else None
        p.to_json = {**p.to_json, "label": label}
        p.show_json = {**p.show_json, **_version_names(track, base), "label": label}
        p.sure = False
    if p.kind == "album_edition":
        p.show_json = {**p.show_json, "manual_review": True}
        p.sure = False
    await _unreject(s, p)
    p.state, p.decided_at, p.decided_by = "open", None, None
    await s.flush()


async def answered(s: AsyncSession, a: int, b: int) -> TidyProposal | None:
    """The open question of joining these two artists, whichever way it was asked (the window of an artist answers
    it: `app.api.artists`)."""
    from sqlalchemy import or_

    return (await s.execute(select(TidyProposal).where(
        TidyProposal.kind == "artist", TidyProposal.state == "open",
        or_((TidyProposal.subject_id == a) & (TidyProposal.to_json["into"].as_integer() == b),
            (TidyProposal.subject_id == b) & (TidyProposal.to_json["into"].as_integer() == a)))
        .limit(1))).scalar_one_or_none()


async def revert(s: AsyncSession, user: User, p: TidyProposal) -> After:
    """Take back what an accepted proposal did. It is not offered again: it was answered."""
    if p.state != "accepted":
        raise Changed("Это предложение не принято")
    after = After(rewrite=set())
    if p.kind == "version" and (p.undo_json or {}).get("duplicate_keep"):
        await _version_duplicate_revert(s, user, p, after)
    else:
        await KINDS[p.kind].revert(s, user, p, after)
    p.state, p.decided_at, p.decided_by = "reverted", utcnow(), user.id
    await s.flush()
    return after


async def review(s: AsyncSession, user: User, p: TidyProposal) -> After | None:
    """A decision taken back whatever it was — the proposal is a question again, in its section's list, a person's to
    answer (not sure any more: the look-through does not do it by itself): an accepted one is undone first, a
    rejected or a reverted one is just open. `Changed`: open already, or the subject is not what
    the proposal was made of any more (an accepted one is then undone all the same and stays «Откачено»)."""
    if p.state == "open":
        raise Changed("Это предложение уже на рассмотрении")
    if p.state == "rejected":
        await _unreject(s, p)
    after = await revert(s, user, p) if p.state == "accepted" else None
    if not await holds(s, p):
        if after is not None:
            return after  # undone, but what it was made of is gone: it stays «Откачено»
        raise Changed("С тех пор это уже изменили — вернуть на рассмотрение нельзя")
    # put back to be looked at by a person: theirs to answer — not done by itself again, however sure it was
    if p.kind == "album_edition":
        p.show_json = {**p.show_json, "manual_review": True}
    p.state, p.decided_at, p.decided_by, p.sure, p.auto, p.run_id = "open", None, None, False, False, None
    await s.flush()
    return after


async def offer(s: AsyncSession, *, kind: str, subject_type: str, subject_id: int, was: dict[str, Any],
                to: dict[str, Any], show: dict[str, Any], by: str, sure: bool, why: str, user_id: int | None = None) -> bool:
    """Write a proposal down, unless the same question was asked before (whatever the answer). Returns whether it
    is new. `user_id`: a listener's own question (shown to them alone); none — the library's, everybody's."""
    import json

    key = hashlib.sha1(json.dumps([kind, subject_type, subject_id, was, to], sort_keys=True, ensure_ascii=False)
                       .encode()).hexdigest()
    res = await s.execute(insert(TidyProposal).values(
        key=key, kind=kind, section=KINDS[kind].section, subject_type=subject_type, subject_id=subject_id,
        was_json=was, to_json=to, show_json=show, by=by, sure=sure, why=why[:300], state="open", created_at=utcnow(),
        user_id=user_id,
    ).on_conflict_do_nothing(index_elements=[TidyProposal.key]).returning(TidyProposal.id))
    return res.scalar_one_or_none() is not None


def _current_import_match():
    from app.imports import review

    p = TidyProposal
    return review.pending().with_only_columns(ImportItem.id).where(
        ImportItem.id == p.was_json["item"].as_integer(), ImportItem.track_id == p.subject_id,
        Import.user_id == p.user_id,
    ).exists()


def visible_open():
    """Check current references for display. Background passes and decisions revalidate the evidence."""
    p = TidyProposal
    into = p.to_json["into"].as_integer()

    def artist_exists(ident):
        return select(Artist.id).where(Artist.id == ident, Artist.merged_into_id.is_(None)).exists()

    def release_exists(ident):
        return select(CatalogRelease.id).where(CatalogRelease.id == ident, CatalogRelease.merged_into_id.is_(None),
                                              CatalogRelease.edition_of_id.is_(None)).exists()

    def main_matches(ident, field):
        return select(TrackFile.id).where(TrackFile.track_id == ident, TrackFile.main,
                                          TrackFile.uid == p.was_json[field].as_string()).exists()

    subject = case(
        (p.subject_type == "track", select(Track.id).where(Track.id == p.subject_id).exists()),
        (p.subject_type == "album", select(Album.id).where(Album.id == p.subject_id).exists()),
        (p.subject_type == "artist", artist_exists(p.subject_id)),
        (p.subject_type == "release", release_exists(p.subject_id)),
        else_=False,
    )
    low, high = func.least(p.subject_id, into), func.greatest(p.subject_id, into)
    artists_apart = ~select(ArtistApart.low_id).where(ArtistApart.low_id == low, ArtistApart.high_id == high).exists()
    artists_unlinked = ~select(ArtistLink.low_id).where(ArtistLink.low_id == low, ArtistLink.high_id == high).exists()
    counterpart = case(
        (p.kind.in_(("double", "listen")), and_(main_matches(p.subject_id, "file_uid"),
            main_matches(p.to_json["keep"].as_integer(), "keep_file_uid"))),
        (p.kind == "version", select(Track.id).where(Track.id == p.to_json["of"].as_integer()).exists()),
        (p.kind.in_(("lyrics", "uncensor")), and_(p.was_json.has_key("recording"), p.was_json.has_key("variant_id"),
            select(Lyrics.track_id).where(Lyrics.track_id == p.subject_id, Lyrics.kind != "none",
                                         Lyrics.variant_id.is_not_distinct_from(p.was_json["variant_id"].as_integer())).exists())),
        (p.kind == "artist", and_(artist_exists(into), artists_apart, artists_unlinked)),
        (p.kind == "twin", artist_exists(into)),
        (p.kind == "album_edition", release_exists(into)),
        (p.kind == "import_match", _current_import_match()),
        else_=True,
    )
    return and_(p.state == "open", subject, counterpart, ~waiting_for_codes())


def waiting_for_codes():
    """A single or an EP that would be put to its album by itself once Spotify says the codes of its recordings
    (`app.tidy.spotify_isrc`): it waits for the data, not for a person — in «Ждём данных», not among the questions.
    One a person asked to look at by hand is theirs."""
    p = TidyProposal
    return and_(p.kind == "album_edition", p.user_id.is_(None),
                p.show_json["spotify_isrc_refs"][0].as_string().is_not(None),
                p.show_json["manual_review"].as_boolean().is_not(True))


async def drop_stale(s: AsyncSession, *, section: str | None = None, track_ids: set[int] | None = None) -> int:
    """The open proposals whose subjects changed or are gone: not questions any more."""
    n = 0
    query = select(TidyProposal).where(TidyProposal.state == "open")
    if section is not None:
        query = query.where(TidyProposal.section == section)
    if track_ids is not None:
        query = query.where(TidyProposal.subject_type == "track",
                            TidyProposal.kind.in_(("title", "cyrillic", *RECORDING_KINDS, "lyrics", "uncensor")),
                            or_(TidyProposal.subject_id.in_(track_ids), recording_peer().in_(track_ids)))
    for p in await s.scalars(query.order_by(TidyProposal.id).with_for_update(skip_locked=True)):
        if not await holds(s, p):
            await s.delete(p)
            n += 1
    await s.flush()
    return n

