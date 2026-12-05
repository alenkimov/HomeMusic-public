"""Library edits (FR-5): rename albums, move/merge tracks, covers, delete to trash.

Files are retagged and relocated together. Navidrome keeps the song/album ids because its PIDs come from our
HOMEMUSIC_TRACK_ID / HOMEMUSIC_ALBUM_ID tags, which never change here (album uid changes only on merge/move,
and then the track is re-linked after the scan by path).
"""

from __future__ import annotations

import asyncio
import logging
import os
import shutil
from datetime import datetime
from pathlib import Path, PurePosixPath
from typing import Any

from sqlalchemy import delete, func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.catalog import registry
from app.config import get_settings
from app.library import tagger
from app.library.artists import credit_line, holder, key, track_credits, trusted_track_credits
from app.library.credits import split_artists
from app.library.files import main_of, of_track
from app.library.importer import (
    _move,
    _write_cover_file,
    album_reldir,
    find_album,
    library_abs,
    lock_library,
    tagdata_for,
    track_reldir,
)
from app.library.layout import same_file, unique_path
from app.matching.normalize import fingerprint
from app.models import (
    Album,
    AlbumArtist,
    AlbumName,
    Artist,
    CatalogRelease,
    Edit,
    Track,
    TrackArtist,
    TrackCover,
    TrackFile,
    utcnow,
)

log = logging.getLogger(__name__)


def _remove_empty_dirs(start: Path) -> None:
    root = get_settings().library_dir.resolve()
    d = start
    while d.resolve() != root and d.is_dir():
        leftovers = [p for p in d.iterdir() if p.name not in ("cover.jpg", ".cover.jpg.part")]
        if leftovers:
            return
        shutil.rmtree(d, ignore_errors=True)
        d = d.parent


async def _album_cover(album: Album) -> bytes | None:
    p = library_abs(album_reldir(album)) / "cover.jpg"
    return await asyncio.to_thread(p.read_bytes) if p.is_file() else None


async def _own_cover(s: AsyncSession, track: Track) -> bytes | None:
    if not track.cover_key:
        return None
    return (await s.execute(select(TrackCover.image).where(TrackCover.track_id == track.id))).scalar_one_or_none()


async def relocate_track(s: AsyncSession, track: Track, album: Album | None, *, cover: bytes | None = None,
                         retag: bool = True, move: bool = True, clean_source: bool = True) -> None:
    """Write album/track fields into the file and — `move` — take it to where the album and its name put it. A
    track without a file only gets the fields.

    A file is moved when its album changes (another folder), not when the track itself is renamed (`move` False):
    Navidrome meets a moved file as a new song first and learns only at the end of its scan that it is the old one,
    so for a while the library showed the track twice. A file's own name is nobody's to read; it stays."""
    files = await of_track(s, track.id) if move else [await main_of(s, track.id)]
    track.album_id = album.id if album else None
    track.album = album.title if album else None
    track.album_artist = album.album_artist if album else None
    if album:
        track.year = album.year or track.year
    else:
        track.track_no = track.disc_no = None
    track.fingerprint = fingerprint(track.artist, track.title)
    own = await _own_cover(s, track) if retag else None
    credits = trusted_track_credits(track, (await track_credits(s, [track.id])).get(track.id, [])) if retag else []
    new_dir_rel = track_reldir(track, album)
    for file in files:
        if file is None or not (old_abs := library_abs(file.path)).is_file():
            continue
        if retag:
            data = tagdata_for(track, album, file, cover=own or cover, artists=[a.name for a in credits])
            await asyncio.to_thread(tagger.write_tags, old_abs, data)
        dest = library_abs(new_dir_rel / old_abs.name)
        if not move or same_file(old_abs, dest):
            continue
        if dest.exists():
            dest = unique_path(dest.parent, old_abs.name)
        await asyncio.to_thread(_move, old_abs, dest)
        file.path = (new_dir_rel / dest.name).as_posix()
        file.nd_song_id = None
        if clean_source:
            await asyncio.to_thread(_remove_empty_dirs, old_abs.parent)


async def update_album(s: AsyncSession, album: Album, **fields) -> Album:
    await lock_library(s)
    old_dir = library_abs(album_reldir(album))
    for k, v in fields.items():
        if v is not None:
            setattr(album, k, v)
    new_dir = library_abs(album_reldir(album))
    cover = await asyncio.to_thread((old_dir / "cover.jpg").read_bytes) if (old_dir / "cover.jpg").is_file() else None
    tracks = (await s.execute(select(Track).where(Track.album_id == album.id))).scalars().all()
    for t in tracks:
        await relocate_track(s, t, album, cover=cover)
    if cover and old_dir != new_dir:
        await asyncio.to_thread(_write_cover_file, new_dir, cover)
        await asyncio.to_thread(_remove_empty_dirs, old_dir)
    album.cover_path = (album_reldir(album) / "cover.jpg").as_posix() if cover else album.cover_path
    await s.flush()
    return album


async def set_album_cover(s: AsyncSession, album: Album, image: bytes) -> Album:
    cover = await asyncio.to_thread(tagger.prepare_cover, image)
    await lock_library(s)
    d = library_abs(album_reldir(album))
    await asyncio.to_thread(_write_cover_file, d, cover)
    album.cover_path = (album_reldir(album) / "cover.jpg").as_posix()
    album.updated_at = utcnow()
    # a track with a cover of its own keeps it
    paths = (await s.execute(select(TrackFile.path).join(Track, Track.id == TrackFile.track_id)
                             .where(Track.album_id == album.id, Track.cover_key.is_(None)))).scalars().all()
    for rel in paths:
        p = library_abs(rel)
        if p.is_file():
            await asyncio.to_thread(tagger.update_tags, p, cover=cover)
    await s.flush()
    return album


async def move_tracks(s: AsyncSession, track_ids: list[int], target: Album) -> list[Album]:
    """Move tracks into `target`; returns source albums that became empty (already deleted)."""
    await lock_library(s)
    cover = await _album_cover(target)
    tracks = (await s.execute(select(Track).where(Track.id.in_(track_ids)))).scalars().all()
    sources = {t.album_id for t in tracks if t.album_id and t.album_id != target.id}
    for t in tracks:
        if t.album_id == target.id:
            continue
        await relocate_track(s, t, target, cover=cover)
    await s.flush()
    removed = []
    for aid in sources:
        n = (await s.execute(select(func.count(Track.id)).where(Track.album_id == aid))).scalar_one()
        if n == 0:
            a = await s.get(Album, aid)
            if a:
                await asyncio.to_thread(_remove_empty_dirs, library_abs(album_reldir(a)))
                removed.append(a)
                await s.delete(a)
    await s.flush()
    return removed


async def merge_albums(s: AsyncSession, source_ids: list[int], target: Album) -> Album:
    """The albums of `source_ids` are `target` (`join_albums` each)."""
    for source in (await s.scalars(select(Album).where(Album.id.in_([i for i in source_ids if i != target.id])))).all():
        await join_albums(s, source, target)
    return target


async def join_albums(s: AsyncSession, source: Album, target: Album) -> dict:
    """`source` is `target`: one album in two (a release whose artist was written two ways). Its tracks move into
    `target` (their files into its folder, under its tags and cover), its names are `target`'s, and it is no more.
    Returns what `part_albums` needs to make it again as it was — its row, credits, names, cover and tracks."""
    import base64

    from app.library import album_names, trash

    await lock_library(s)
    cover = await _album_cover(source)
    source_release = await registry.remember_library(s, source)
    target_release = await registry.remember_library(s, target)
    names = (await album_names.listed(s, [source.id])).get(source.id, [])
    had = set((await s.scalars(select(AlbumName.key).where(AlbumName.album_id == target.id))).all())
    record = {
        "album": trash.row_of(source),
        "artists": [list(r) for r in (await s.execute(select(AlbumArtist.artist_id, AlbumArtist.position)
                                                      .where(AlbumArtist.album_id == source.id))).all()],
        "names": [[n.name, n.source] for n in names],
        "cover": base64.b64encode(cover).decode() if cover else None,
        "tracks": list((await s.scalars(select(Track.id).where(Track.album_id == source.id))).all()),
    }
    title = source.title
    children = await registry.join_editions(s, source_release, target_release)
    record["editions"] = {"source": source_release.id, "target": target_release.id, "children": children}
    await move_tracks(s, record["tracks"], target)
    if (await s.get(Album, source.id)) is not None:  # no track: `move_tracks` did not see it go
        await s.delete(source)
        await s.flush()
    await album_names.add(s, target, title, "renamed")
    for name, src in record["names"]:
        await album_names.add(s, target, name, src)
    await s.flush()
    record["added_names"] = sorted(set((await s.scalars(select(AlbumName.key).where(AlbumName.album_id == target.id))).all()) - had)
    return record


async def part_albums(s: AsyncSession, target: Album, record: dict) -> Album:
    """`join_albums` taken back: the album is again — under its old id while nothing has taken it — with its
    credits, names and cover, and its tracks that are still in `target` go back into it."""
    import base64

    from app.library import album_names, trash

    await lock_library(s)
    cols = trash.back_of(Album, record["album"])
    if await s.get(Album, cols.get("id")) is not None:
        cols.pop("id")
    album = Album(**cols)
    s.add(album)
    await s.flush()
    for artist_id, position in record.get("artists") or []:
        await s.execute(insert(AlbumArtist).values(album_id=album.id, artist_id=artist_id, position=position)
                        .on_conflict_do_nothing())
    if record.get("added_names"):
        await s.execute(delete(AlbumName).where(AlbumName.album_id == target.id, AlbumName.key.in_(record["added_names"])))
    for name, src in record.get("names") or []:
        await album_names.add(s, album, name, src)
    if record.get("cover"):
        folder = library_abs(album_reldir(album))
        await asyncio.to_thread(_write_cover_file, folder, base64.b64decode(record["cover"]))
        album.cover_path = (album_reldir(album) / "cover.jpg").as_posix()
    else:
        album.cover_path = None
    await s.flush()
    back = list((await s.scalars(select(Track.id).where(Track.id.in_(record.get("tracks") or []),
                                                        Track.album_id == target.id))).all())
    await move_tracks(s, back, album)
    if edition := record.get("editions"):
        await registry.lock_editions(s)
        source = await s.get(CatalogRelease, edition["source"])
        if source and source.edition_of_id == edition["target"]:
            source.edition_of_id = None
            source.album_id = album.id
            await s.execute(update(CatalogRelease).where(
                CatalogRelease.id.in_(edition["children"]), CatalogRelease.edition_of_id == edition["target"],
            ).values(edition_of_id=source.id))
    return album


async def update_track(s: AsyncSession, track: Track, **fields) -> Track:
    await lock_library(s)
    for k, v in fields.items():
        if v is not None:
            setattr(track, k, v)
    album = await s.get(Album, track.album_id) if track.album_id else None
    if album is None:
        track.fingerprint = fingerprint(track.artist, track.title)
        file = await main_of(s, track.id)
        p = library_abs(file.path) if file else None
        if p is not None and p.is_file():
            await asyncio.to_thread(tagger.update_tags, p, **{k: v for k, v in fields.items() if v is not None})
        await s.flush()
        return track
    await relocate_track(s, track, album, cover=await _album_cover(album), move=False)
    await s.flush()
    return track


async def retag_credits(s: AsyncSession, track: Track, line: str, names: list[str]) -> None:
    """Write just the credits, including on alternate files of the recording."""
    await lock_library(s)
    for file in await of_track(s, track.id):
        path = library_abs(file.path)
        if path.is_file():
            await asyncio.to_thread(tagger.update_tags, path, artist=line, artists=names)
    track.artist = line
    track.fingerprint = fingerprint(line, track.title)
    await s.flush()


async def trash_track(s: AsyncSession, track: Track, user_id: int | None = None, *, kept: bool = True) -> None:
    """Move the track's files to MUSIC_ROOT/.trash/<date>/<path> (purged after N days) and delete the track. What it
    was is written down first, so that it can be brought back while its files are kept (library/trash.py) — unless
    `kept` is False: what the Hub clears by itself (a mix's tracks nobody took) is nobody's to bring back."""
    from app.library import trash

    await lock_library(s)
    moved: dict[int, str] = {}
    for file in await of_track(s, track.id):
        src = library_abs(file.path)
        if src.is_file():
            dest = get_settings().trash_dir / datetime.now().strftime("%Y-%m-%d") / Path(*PurePosixPath(file.path).parts)
            if dest.exists():
                dest = unique_path(dest.parent, dest.name)
            await asyncio.to_thread(_move, src, dest)
            await asyncio.to_thread(_remove_empty_dirs, src.parent)
            moved[file.id] = str(dest.resolve())
    album_id = track.album_id
    last = album_id is not None and (await s.execute(select(func.count(Track.id)).where(
        Track.album_id == album_id, Track.id != track.id))).scalar_one() == 0
    album = await s.get(Album, album_id) if last else None
    if kept:
        await trash.remember(s, track, moved, user_id, album)
    await s.delete(track)
    await s.flush()
    if album is not None:  # its last track is gone: the album goes with it
        await s.delete(album)


def purge_trash(days: int) -> int:
    root = get_settings().trash_dir
    if not root.is_dir():
        return 0
    cutoff = datetime.now().timestamp() - days * 86400
    n = 0
    for d in root.iterdir():
        try:
            if d.is_dir() and d.stat().st_mtime < cutoff:
                shutil.rmtree(d, ignore_errors=True)
                n += 1
        except OSError:
            continue
    return n


def file_size(path: Path) -> int:
    try:
        return os.path.getsize(path)
    except OSError:
        return 0


async def _names_of(s: AsyncSession, table: Any, column: Any, owner_id: int) -> list[Artist]:
    return list((await s.execute(select(Artist).join(table, table.artist_id == Artist.id).where(column == owner_id).order_by(table.position))).scalars())


async def rewrite(s: AsyncSession, artist: Artist, user_id: int | None = None) -> int:
    """Write the artist's music in their name: the lines of the tracks and albums credited to them — the rows and
    the files' tags. An album that becomes the same as one the artist has is joined with it. Returns how many
    tracks and albums changed. It may be run again: what is already right is left."""

    changed = 0
    albums = (await s.execute(select(Album).join(AlbumArtist, AlbumArtist.album_id == Album.id).where(AlbumArtist.artist_id == artist.id))).scalars().all()
    for album in albums:
        parts = split_artists(album.album_artist)
        theirs = await _names_of(s, AlbumArtist, AlbumArtist.album_id, album.id)
        if len(theirs) != len(parts):
            continue
        new = credit_line(album.album_artist, parts, theirs)
        if new == album.album_artist:
            continue
        same = await find_album(s, title=album.title, album_artist=new, deezer_album_id=album.deezer_album_id)
        s.add(Edit(target_type="album", target_id=album.id, user_id=user_id, changes_json={"album_artist": [album.album_artist, new]}))
        if same is not None and same.id != album.id:
            await merge_albums(s, [album.id], same)
        else:
            await update_album(s, album, album_artist=new)
        changed += 1
    tracks = (await s.execute(select(Track).join(TrackArtist, TrackArtist.track_id == Track.id).where(TrackArtist.artist_id == artist.id))).scalars().all()
    for track in tracks:
        parts = split_artists(track.artist)
        theirs = await _names_of(s, TrackArtist, TrackArtist.track_id, track.id)
        if len(theirs) == len(parts):
            new = credit_line(track.artist, parts, theirs)
            if new != track.artist:
                s.add(Edit(target_type="track", target_id=track.id, user_id=user_id, changes_json={"artist": [track.artist, new]}))
                await update_track(s, track, artist=new)
                track.fingerprint = fingerprint(track.artist, track.title)
                changed += 1
        if track.album_id is None and track.album_artist and key(track.album_artist) != key(artist.name):
            own = await holder(s, track.album_artist)
            if own is not None and own.id == artist.id:
                track.album_artist = artist.name
    await s.flush()
    return changed
