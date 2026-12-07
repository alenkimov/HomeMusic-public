"""One album in pieces: albums of one name and one main artist among the files a listener looks after, offered for
joining («Объединение альбомов»), unless someone called them separate releases."""

from __future__ import annotations

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.library import access, artists
from app.library.credits import split_artists
from app.library.importer import has_cover
from app.library.schemas import SplitAlbumsOut, SplitCreditOut, SplitPartOut, SplitSourceOut
from app.models.accounts import User
from app.models.imports import Import, ImportItem
from app.models.library import Album, AlbumSplitDismissal, Track, TrackFile


def key_of(ids) -> str:
    return ",".join(str(i) for i in sorted(set(ids)))


def _split_keys(user: User):
    return (
        select(Album.split_key)
        .where(access.albums_of(user), Album.split_key.is_not(None))
        .group_by(Album.split_key)
        .having(func.count(Album.id) >= 2)
    )


async def split_groups(s: AsyncSession, user: User) -> list[list[Album]]:
    """The albums in pieces among the files `user` looks after: groups of one name and one main artist."""

    rows = (await s.execute(
        select(Album).where(access.albums_of(user), Album.split_key.in_(_split_keys(user)))
    )).scalars().all()
    groups: dict[str, list[Album]] = {}
    for a in rows:
        if a.split_key:
            groups.setdefault(a.split_key, []).append(a)
    return [albums for albums in groups.values() if len(albums) >= 2]


async def waiting(s: AsyncSession, user: User) -> int:
    """How many of those groups wait for an answer (none called separate releases)."""

    rows = (await s.execute(
        select(Album.split_key, Album.id).where(access.albums_of(user), Album.split_key.in_(_split_keys(user)))
    )).all()
    groups: dict[str, list[int]] = {}
    for split_key, album_id in rows:
        if split_key:
            groups.setdefault(split_key, []).append(album_id)
    keys = [key_of(ids) for ids in groups.values() if len(ids) >= 2]
    if not keys:
        return 0
    dismissed = set((await s.execute(select(AlbumSplitDismissal.key).where(AlbumSplitDismissal.key.in_(keys)))).scalars().all())
    return sum(k not in dismissed for k in keys)


async def parts(s: AsyncSession, user: User) -> list[SplitAlbumsOut]:
    """The groups of albums in pieces among the files `user` looks after, each with the album to join the rest into
    (the one with the most tracks first), its parts' tracks in order, their credits and where they came from; a
    group someone called separate releases is `dismissed`."""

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
        key = key_of(a.id for a in albums)
        out.append(SplitAlbumsOut(
            title=albums[0].title, target_id=albums[0].id, key=key, dismissed=key in dismissed,
            albums=[SplitPartOut(id=a.id, title=a.title, album_artist=a.album_artist, year=a.year,
                                 track_count=len(tracks.get(a.id, [])), track_ids=tracks.get(a.id, []),
                                 has_cover=has_cover(a), artists=linked(a.id), sources=came.get(a.id, []))
                    for a in albums]))
    return sorted(out, key=lambda g: g.title.casefold())


async def dismiss(s: AsyncSession, user: User, album_ids: list[int]) -> None:
    """«Это разные альбомы»: this group is not offered for joining again (until it gains or loses an album)."""
    key = key_of(album_ids)
    if (await s.execute(select(AlbumSplitDismissal.id).where(AlbumSplitDismissal.key == key))).first() is None:
        s.add(AlbumSplitDismissal(key=key, album_ids=sorted(set(album_ids)), user_id=user.id))


async def restore(s: AsyncSession, album_ids: list[int]) -> None:
    """The group called separate releases is offered for joining again."""
    await s.execute(delete(AlbumSplitDismissal).where(AlbumSplitDismissal.key == key_of(album_ids)))
