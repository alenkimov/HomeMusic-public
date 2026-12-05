"""Own library: its albums — listed, edited, merged, the pieces of one album put together (FR-4 «В коллекцию»,
FR-5 editor). What albums, tracks, covers and files share is here too.

The files are looked after by who brought them and by the admins (`app/library/access.py`)."""

from __future__ import annotations

import asyncio
import uuid
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import Field, StringConstraints
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.schemas.common import OkOut
from app.api.schemas.library import (
    AlbumArtistsIn,
    AlbumArtistsOut,
    AlbumCreateIn,
    AlbumEditOut,
    AlbumMergeIn,
    AlbumNameIn,
    AlbumPatchIn,
    AlbumRenameIn,
    ArtistShownOut,
    LibAlbumOut,
    LibTrackOut,
)
from app.auth import current_user
from app.catalog import registry
from app.catalog.models import CatalogAlbum
from app.catalog.release_editions import editable_release, release_spec
from app.db import get_session
from app.events import bus
from app.jobs.queue import notify
from app.jobs.scan_schedule import enqueue_scan
from app.library import access, album_names, artists, editor, edits, tagger
from app.library.artwork import album_cover_url
from app.library.credits import main_artist, split_artists
from app.library.files import mains
from app.library.importer import album_reldir, get_or_create_album
from app.library.layout import library_abs, lock_library
from app.matching.normalize import normalize_title
from app.models.accounts import User
from app.models.catalog import CatalogRelease, CatalogReleaseRef
from app.models.imports import Import, ImportItem
from app.models.library import Album, AlbumName, AlbumSplitDismissal, Track, TrackFile
from app.schema import Schema

router = APIRouter(tags=["library"])


def track_out(t: Track, f: TrackFile | None) -> LibTrackOut:
    """A track of the library with what its file is (`f`: the file that plays it)."""
    return LibTrackOut(
        id=t.id, nd_song_id=t.nd_song_id, album_id=t.album_id, artist=t.artist, title=t.title, album=t.album,
        album_artist=t.album_artist, track_no=t.track_no, disc_no=t.disc_no, year=t.year, duration_s=t.duration_s,
        bitrate_kbps=f.bitrate_kbps if f else None, codec=f.codec if f else None, explicit=t.explicit,
        source=f.source if f else None, locked=bool(f and f.locked), warnings=(f.warnings if f else None) or [],
        path=f.path if f else "",
    )


def _has_cover(a: Album) -> bool:
    return (library_abs(album_reldir(a)) / "cover.jpg").is_file()


async def album_out(s: AsyncSession, a: Album, user: User, *, with_tracks: bool = False) -> LibAlbumOut:
    """The album as `user` sees it among their files: their own tracks of it (an admin: all)."""
    tracks = (
        await s.execute(select(Track).where(Track.album_id == a.id, access.tracks_of(user))
                        .order_by(Track.disc_no, Track.track_no, Track.id))
    ).scalars().all()
    files = await mains(s, [t.id for t in tracks]) if with_tracks else {}
    return LibAlbumOut(
        id=a.id, uid=a.uid, title=a.title, album_artist=a.album_artist, year=a.year, release_type=a.release_type,
        genre=a.genre, deezer_album_id=a.deezer_album_id, track_count=len(tracks), has_cover=_has_cover(a),
        cover_url=album_cover_url(a),
        can_edit=await access.owns_album(s, user, a),
        tracks=[track_out(t, files.get(t.id)) for t in tracks] if with_tracks else None,
    )


async def _track(s: AsyncSession, track_id: int) -> Track:
    """A track to put right: anybody signed in may (app/library/edits.py) — the library is everybody's."""
    t = await s.get(Track, track_id)
    if t is None:
        raise HTTPException(404, "Трек не найден")
    return t


async def _album(s: AsyncSession, album_id: int) -> Album:
    a = await s.get(Album, album_id)
    if a is None:
        raise HTTPException(404, "Альбом не найден")
    return a


async def _after_edit(s: AsyncSession, user: User, album_id: int | None) -> None:
    await enqueue_scan(s)
    await s.commit()
    notify()
    bus.publish(user.id, "library", {"kind": "changed", "album_id": album_id})


@router.get("/api/library/albums", response_model=list[LibAlbumOut])
async def list_albums(q: str | None = None, offset: int = 0, limit: int = Query(50, le=200),
                      user: User = Depends(current_user), s: AsyncSession = Depends(get_session, scope="function")):
    rows = (await s.execute(select(Album).where(access.albums_of(user)).order_by(Album.updated_at.desc()))).scalars().all()
    if q:
        titles = await album_names.listed(s)
        words = artists.fold(q).split()
        rows = [a for a in rows if all(w in artists.fold(" ".join(
            [a.album_artist, a.title, *(row.name for row in titles.get(a.id, []))]
        )) for w in words)]
    rows = rows[offset: offset + limit]
    counts = dict((await s.execute(
        select(Track.album_id, func.count(Track.id)).where(Track.album_id.in_([a.id for a in rows]), access.tracks_of(user))
        .group_by(Track.album_id)
    )).all())
    return [
        LibAlbumOut(id=a.id, uid=a.uid, title=a.title, album_artist=a.album_artist, year=a.year,
                    release_type=a.release_type, genre=a.genre, deezer_album_id=a.deezer_album_id,
                    track_count=counts.get(a.id, 0), has_cover=_has_cover(a),
                    can_edit=await access.owns_album(s, user, a))
        for a in rows
    ]


def _split_key(ids) -> str:
    return ",".join(str(i) for i in sorted(set(ids)))


async def split_groups(s: AsyncSession, user: User) -> list[list[Album]]:
    """The albums in pieces among the files `user` looks after: groups of one name and one main artist."""

    rows = (await s.execute(select(Album).where(access.albums_of(user)))).scalars().all()
    groups: dict[tuple[str, str], list[Album]] = {}
    for a in rows:
        key = (normalize_title(a.title).text, main_artist(a.album_artist).casefold())
        if key[0] and key[1]:
            groups.setdefault(key, []).append(a)
    return [albums for albums in groups.values() if len(albums) >= 2]


async def split_waiting(s: AsyncSession, user: User) -> int:
    """How many of those groups wait for an answer (none called separate releases)."""

    dismissed = set((await s.execute(select(AlbumSplitDismissal.key))).scalars().all())
    return sum(_split_key(a.id for a in g) not in dismissed for g in await split_groups(s, user))


class SplitCreditOut(Schema):
    name: str
    id: int | None  # the Hub's artist; none: nobody known by the name


class SplitSourceOut(Schema):
    """Where a part came from: a transfer of a service, or the source its files were downloaded from."""

    kind: Literal["import", "file"]
    service: str
    count: int  # its tracks that came so


class SplitPartOut(Schema):
    id: int
    title: str
    album_artist: str
    year: int | None
    track_count: int
    track_ids: list[int]  # in order: their cards are `POST /api/tracks/cards`
    has_cover: bool
    artists: list[SplitCreditOut]  # the part's credits, each with its page
    sources: list[SplitSourceOut]


class SplitAlbumsOut(Schema):
    title: str
    target_id: int  # the part the rest are joined into: the one with the most tracks
    key: str
    dismissed: bool  # someone said they are separate releases
    albums: list[SplitPartOut]


@router.get("/api/library/albums/split")
async def split_albums(user: User = Depends(current_user),
                       s: AsyncSession = Depends(get_session, scope="function")) -> list[SplitAlbumsOut]:
    """Albums that are one album in pieces: the same name, and artists that differ only by who is a guest («Три дня
    дождя» and «Три дня дождя, Роки») — a file that names no artist of its album is filed by its own artists. Each
    group with the one to join the rest into (the one with the most tracks), each album with its tracks in order
    (their cards: `POST /api/tracks/cards`). Among the files the asker looks after. A group someone called separate
    releases («Это разные альбомы») is `dismissed`: «Объединение альбомов» shows it apart and does not count it."""

    split = await split_groups(s, user)
    ids = [a.id for albums in split for a in albums]
    tracks: dict[int, list[int]] = {}
    if ids:
        for album_id, track_id in (await s.execute(
                select(Track.album_id, Track.id).where(Track.album_id.in_(ids))
                .order_by(Track.album_id, Track.disc_no.nulls_last(), Track.track_no.nulls_last(), Track.id))).all():
            tracks.setdefault(album_id, []).append(track_id)
    dismissed = set((await s.execute(select(AlbumSplitDismissal.key))).scalars().all())
    # each credit of a part with its page, as on the album's own page

    credits = {a.id: split_artists(a.album_artist) or [a.album_artist] for albums in split for a in albums}
    names = await artists.reader(s, (n for ns in credits.values() for n in ns))

    # where each part came from: a transfer of which service, the sources its files were downloaded from, an upload

    came: dict[int, list[SplitSourceOut]] = {}
    if ids:
        for album_id, service, n in (await s.execute(
                select(Track.album_id, Import.source, func.count(func.distinct(Track.id)))
                .join(ImportItem, ImportItem.track_id == Track.id).join(Import, Import.id == ImportItem.import_id)
                .where(Track.album_id.in_(ids)).group_by(Track.album_id, Import.source)
                .order_by(func.count(func.distinct(Track.id)).desc()))).all():
            came.setdefault(album_id, []).append(SplitSourceOut(kind="import", service=service, count=n))
        for album_id, service, n in (await s.execute(
                select(Track.album_id, TrackFile.source, func.count(func.distinct(Track.id)))
                .join(TrackFile, TrackFile.track_id == Track.id)
                .where(Track.album_id.in_(ids)).group_by(Track.album_id, TrackFile.source)
                .order_by(func.count(func.distinct(Track.id)).desc()))).all():
            if service is not None:  # the files whose source is not known say nothing of where the part came from
                came.setdefault(album_id, []).append(SplitSourceOut(kind="file", service=service, count=n))

    def linked(album_id: int) -> list[SplitCreditOut]:
        return [SplitCreditOut(name=n, id=hit[0] if (hit := names.artist(n)) else None) for n in credits[album_id]]

    out = []
    for albums in split:
        albums.sort(key=lambda a: (-len(tracks.get(a.id, [])), a.id))
        key = _split_key(a.id for a in albums)
        out.append(SplitAlbumsOut(
            title=albums[0].title, target_id=albums[0].id, key=key, dismissed=key in dismissed,
            albums=[SplitPartOut(id=a.id, title=a.title, album_artist=a.album_artist, year=a.year,
                                 track_count=len(tracks.get(a.id, [])), track_ids=tracks.get(a.id, []),
                                 has_cover=_has_cover(a), artists=linked(a.id), sources=came.get(a.id, []))
                    for a in albums]))
    return sorted(out, key=lambda g: g.title.casefold())


class SplitIn(Schema):
    album_ids: list[int] = Field(min_length=2, max_length=100)


@router.post("/api/library/albums/split/dismiss")
async def dismiss_split(body: SplitIn, user: User = Depends(current_user),
                        s: AsyncSession = Depends(get_session, scope="function")) -> OkOut:
    """«Это разные альбомы»: this group is not offered for joining again (until it gains or loses an album)."""

    for album_id in body.album_ids:
        await access.need_album(s, user, album_id)
    key = _split_key(body.album_ids)
    if (await s.execute(select(AlbumSplitDismissal.id).where(AlbumSplitDismissal.key == key))).first() is None:
        s.add(AlbumSplitDismissal(key=key, album_ids=sorted(set(body.album_ids)), user_id=user.id))
    await s.commit()
    return OkOut()


@router.post("/api/library/albums/split/restore")
async def restore_split(body: SplitIn, user: User = Depends(current_user),
                        s: AsyncSession = Depends(get_session, scope="function")) -> OkOut:
    """The group called separate releases is offered for joining again."""
    from sqlalchemy import delete


    for album_id in body.album_ids:
        await access.need_album(s, user, album_id)
    await s.execute(delete(AlbumSplitDismissal).where(AlbumSplitDismissal.key == _split_key(body.album_ids)))
    await s.commit()
    return OkOut()


@router.post("/api/library/albums", response_model=LibAlbumOut)
async def create_album(body: AlbumCreateIn, user: User = Depends(current_user), s: AsyncSession = Depends(get_session, scope="function")):
    a = Album(uid=str(uuid.uuid4()), title=body.title.strip(), album_artist=body.album_artist.strip(), year=body.year,
              genre=body.genre, release_type=body.release_type, created_by=user.id)
    s.add(a)
    await s.flush()
    return await album_out(s, a, user, with_tracks=True)


@router.get("/api/library/albums/{album_id}", response_model=LibAlbumOut)
async def get_album(album_id: int, user: User = Depends(current_user), s: AsyncSession = Depends(get_session, scope="function")):
    return await album_out(s, await access.need_album(s, user, album_id), user, with_tracks=True)


@router.patch("/api/library/albums/{album_id}", response_model=LibAlbumOut)
async def patch_album(album_id: int, body: AlbumPatchIn, user: User = Depends(current_user),
                      s: AsyncSession = Depends(get_session, scope="function")):
    a = await _album(s, album_id)
    await edits.update_album(s, user, a, **body.model_dump(exclude_unset=True))
    await _after_edit(s, user, a.id)
    return await album_out(s, a, user, with_tracks=True)


class AlternateNameIn(Schema):
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=512)]


async def _album_edit_target(
    s: AsyncSession, album_id: int | None, ref: str | None,
) -> tuple[Album | None, CatalogAlbum | None]:
    if (album_id is None) == (ref is None):
        raise HTTPException(422, "Укажи альбом или ссылку на каталог")
    if album_id is not None:
        return await _album(s, album_id), None

    assert ref is not None
    release, local = await editable_release(s, ref)
    return local, release


async def _album_edit_info(
    s: AsyncSession, user: User, local: Album | None, release: CatalogAlbum | None,
) -> AlbumEditOut:
    assert local is not None or release is not None
    title = local.title if local is not None else release.title
    artist = local.album_artist if local is not None else release.artist
    known = (await album_names.listed(s, [local.id])).get(local.id, []) if local is not None else []
    names = {row.key: {"id": row.id if row.source != "catalog" else None, "name": row.name, "source": row.source}
             for row in known if row.key != artists.key(title)}
    if release is not None:
        for name in [release.title, *release.alternate_titles]:
            if (key := artists.key(name)) and key != artists.key(title):
                names[key] = {"id": None, "name": name, "source": "catalog"}
    return AlbumEditOut(album_id=local.id if local is not None else None, title=title, album_artist=artist,
                        names=list(names.values()), can_edit=local is None or await access.owns_album(s, user, local),
                        from_catalog=await _of_catalog(s, local, release))


async def _of_catalog(s: AsyncSession, local: Album | None, release: CatalogAlbum | None) -> bool:
    """A release of a catalog (or the library's album of one): its artist is the catalog's. The library's own album
    is given as a «release» too when opened by its address (`lib:…`): what it is, its album tells."""
    if (release is not None and not release.ref.startswith("lib:")) or local is None:
        return True

    # a catalog's id, a catalog's record of the release the registry ties to it (the registry keeps one of an album
    # of one's own too, with no record), or a name a catalog gave it
    return local.deezer_album_id is not None or bool(await s.scalar(
        select(CatalogReleaseRef.ref).join(CatalogRelease, CatalogRelease.id == CatalogReleaseRef.release_id)
        .where(CatalogRelease.album_id == local.id).limit(1))) or bool(await s.scalar(
        select(AlbumName.id).where(AlbumName.album_id == local.id, AlbumName.source == "catalog").limit(1)))


async def _ensure_album_edit(
    s: AsyncSession, user: User, local: Album | None, release: CatalogAlbum | None,
) -> Album:
    if local is None:
        assert release is not None
        await lock_library(s)
        local = await get_or_create_album(s, release_spec(release, user))
        await s.commit()
    if not await access.owns_album(s, user, local):
        raise HTTPException(403, "Изменить названия этого альбома может администратор")
    return local


async def _keep_catalog_album_names(s: AsyncSession, local: Album, release: CatalogAlbum | None) -> None:
    if release is not None:
        for name in [release.title, *release.alternate_titles]:
            await album_names.add(s, local, name, "catalog")
        row = await registry.by_address(s, release.ref)
        if row is not None and row.album_id is None:
            row.album_id = local.id


@router.get("/api/library/album-edit", response_model=AlbumEditOut)
async def get_album_edit(album_id: int | None = None, ref: str | None = None, user: User = Depends(current_user),
                         s: AsyncSession = Depends(get_session, scope="function")):
    local, release = await _album_edit_target(s, album_id, ref)
    return await _album_edit_info(s, user, local, release)


@router.patch("/api/library/album-edit", response_model=AlbumEditOut)
async def rename_album(body: AlbumRenameIn, album_id: int | None = None, ref: str | None = None,
                       user: User = Depends(current_user), s: AsyncSession = Depends(get_session, scope="function")):
    local, release = await _album_edit_target(s, album_id, ref)
    if await _of_catalog(s, local, release):
        # a catalog's release: its artist is the catalog's, and its name one of those it is known by
        was = local.album_artist if local is not None else release.artist if release is not None else ""
        if body.album_artist is not None and artists.key(body.album_artist) != artists.key(was):
            raise HTTPException(409, edits.ARTIST_FIXED)
        known = {artists.key(n["name"]) for n in (await _album_edit_info(s, user, local, release)).model_dump()["names"]}
        known.add(artists.key(local.title if local is not None else release.title))
        if artists.key(body.title) not in known:
            raise HTTPException(409, "Название альбома из каталога выбирают из его названий — своё сначала добавьте")
    local = await _ensure_album_edit(s, user, local, release)
    await edits.update_album(s, user, local, **body.model_dump(exclude_unset=True))
    await _keep_catalog_album_names(s, local, release)
    await _after_edit(s, user, local.id)
    return await _album_edit_info(s, user, local, release)


@router.post("/api/library/album-edit/names", response_model=AlbumEditOut)
async def add_album_name(body: AlternateNameIn, album_id: int | None = None, ref: str | None = None,
                         user: User = Depends(current_user), s: AsyncSession = Depends(get_session, scope="function")):
    local, release = await _album_edit_target(s, album_id, ref)
    local = await _ensure_album_edit(s, user, local, release)
    await _keep_catalog_album_names(s, local, release)
    await album_names.add(s, local, body.name, "manual")
    return await _album_edit_info(s, user, local, release)


@router.patch("/api/library/album-edit/names/{name_id}", response_model=AlbumEditOut)
async def edit_album_name(name_id: int, body: AlbumNameIn, album_id: int | None = None, ref: str | None = None,
                          user: User = Depends(current_user), s: AsyncSession = Depends(get_session, scope="function")):
    """Put one of the names of an album of one's own right (the catalog's names of a catalog's release stay theirs)."""
    local, release = await _album_edit_target(s, album_id, ref)
    if local is None or await _of_catalog(s, local, release):
        raise HTTPException(409, "Названия альбома из каталога не правят — можно добавить своё")
    local = await _ensure_album_edit(s, user, local, release)
    try:
        await album_names.edit(s, local, name_id, body.name)
    except LookupError as e:
        raise HTTPException(404, str(e)) from e
    except ValueError as e:
        raise HTTPException(409, str(e)) from e
    return await _album_edit_info(s, user, local, release)


async def _own_album(s: AsyncSession, user: User, album_id: int) -> Album:
    a = await _album(s, album_id)
    if await _of_catalog(s, a, None):
        raise HTTPException(409, edits.ARTIST_FIXED)
    if not await access.owns_album(s, user, a):
        raise HTTPException(403, "Изменить исполнителей этого альбома может администратор")
    return a


async def _album_artists_out(s: AsyncSession, a: Album) -> AlbumArtistsOut:
    theirs = await edits.artists_of_album(s, a)
    ids = [x.id for x in theirs]
    tracks = (await s.execute(select(Track).where(Track.album_id == a.id))).scalars().all()
    same = 0
    for t in tracks:
        same += [x.id for x in (await edits.artists_of_track(s, t))[0]] == ids
    return AlbumArtistsOut(album_id=a.id, title=a.title, artists=[ArtistShownOut(id=x.id, name=x.name) for x in theirs],
                           tracks=same)


@router.get("/api/library/albums/{album_id}/artists", response_model=AlbumArtistsOut)
async def album_artists(album_id: int, user: User = Depends(current_user),
                        s: AsyncSession = Depends(get_session, scope="function")):
    """«Исполнители» of an album of one's own: who it is by, in order."""
    return await _album_artists_out(s, await _own_album(s, user, album_id))


@router.put("/api/library/albums/{album_id}/artists", response_model=AlbumArtistsOut)
async def set_album_artists(album_id: int, body: AlbumArtistsIn, user: User = Depends(current_user),
                            s: AsyncSession = Depends(get_session, scope="function")):
    a = await _own_album(s, user, album_id)
    try:
        theirs = await edits.picked(s, [x.model_dump() for x in body.artists])
    except ValueError as e:
        raise HTTPException(422, str(e)) from e
    await edits.set_album_artists(s, user, a, theirs, tracks=body.tracks)
    await _after_edit(s, user, a.id)
    return await _album_artists_out(s, a)


@router.delete("/api/library/album-edit/names/{name_id}", response_model=AlbumEditOut)
async def drop_album_name(name_id: int, album_id: int | None = None, ref: str | None = None,
                          user: User = Depends(current_user), s: AsyncSession = Depends(get_session, scope="function")):
    local, release = await _album_edit_target(s, album_id, ref)
    if local is None:
        raise HTTPException(404, "Название не найдено")
    local = await _ensure_album_edit(s, user, local, release)
    await album_names.drop(s, local, name_id)
    return await _album_edit_info(s, user, local, release)


async def _cover_bytes(s: AsyncSession, a: Album | None) -> bytes | None:
    """An album's picture: its cover.jpg, else the one in its first file."""
    if a is None:
        return None
    p = library_abs(album_reldir(a)) / "cover.jpg"
    if p.is_file():
        return await asyncio.to_thread(p.read_bytes)
    t = (await s.execute(select(Track).where(Track.album_id == a.id, Track.path.is_not(None)).limit(1))).scalar_one_or_none()
    f = library_abs(t.path) if t is not None else None
    return await asyncio.to_thread(tagger.read_cover, f) if f is not None and f.is_file() else None


@router.post("/api/library/albums/merge", response_model=LibAlbumOut)
async def merge(body: AlbumMergeIn, user: User = Depends(current_user), s: AsyncSession = Depends(get_session, scope="function")):
    target = await access.need_own_album(s, user, body.target_id)
    for source_id in body.source_ids:
        await access.need_own_album(s, user, source_id)
    # «Объединение альбомов» chooses the name, the artist and the picture of what comes out; the picture is read
    # before its part is gone
    cover = None
    if body.cover_from is not None and body.cover_from != target.id:
        if body.cover_from not in body.source_ids:
            raise HTTPException(400, "Обложка — только одной из объединяемых частей")
        cover = await _cover_bytes(s, await s.get(Album, body.cover_from))
    await editor.merge_albums(s, body.source_ids, target)
    if body.title or body.album_artist:
        await edits.update_album(s, user, target, title=body.title, album_artist=body.album_artist)
    if cover:
        await edits.set_album_cover(s, user, target, cover)
    await _after_edit(s, user, target.id)
    return await album_out(s, target, user, with_tracks=True)
