"""The library's albums as a listener finds them: the ones among the files they look after, by words of their
names (other names and spellings too), with their tracks."""

from __future__ import annotations

from sqlalchemy import exists, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.catalog import registry as release_registry
from app.catalog.models import split_ref
from app.library import access, artists
from app.models.accounts import User
from app.models.catalog import CatalogRelease, CatalogReleaseRef
from app.models.library import Album, AlbumName, Track, TrackFile


async def found(s: AsyncSession, user: User, q: str | None, *, offset: int, limit: int) -> list[Album]:
    """The user's albums, the latest changed first; `q`: those whose artist, title or another name has every word
    of it, Cyrillic and Latin read as one (`artists.fold`)."""
    stmt = select(Album).where(access.albums_of(user))
    if q:
        for word in artists.fold(q).split():
            stmt = stmt.where(or_(
                Album.search_folded.contains(word, autoescape=True),
                exists(select(1).where(AlbumName.album_id == Album.id, AlbumName.folded.contains(word, autoescape=True))),
            ))
    return list((await s.execute(stmt.order_by(Album.updated_at.desc()).offset(offset).limit(limit))).scalars())


async def tracks_counted(s: AsyncSession, user: User, rows: list[Album]) -> dict[int, int]:
    """How many tracks of each album the user looks after."""
    if not rows:
        return {}
    return dict((await s.execute(
        select(Track.album_id, func.count(Track.id)).where(Track.album_id.in_([a.id for a in rows]), access.tracks_of(user))
        .group_by(Track.album_id)
    )).all())


async def tracks_seen(s: AsyncSession, user: User, a: Album) -> list[Track]:
    """The album's tracks the user looks after (an admin: all), in order."""
    return list((await s.execute(select(Track).where(Track.album_id == a.id, access.tracks_of(user))
                                 .order_by(Track.disc_no, Track.track_no, Track.id))).scalars())


async def tracks_of(s: AsyncSession, a: Album) -> list[Track]:
    return list((await s.execute(select(Track).where(Track.album_id == a.id))).scalars())


async def first_with_file(s: AsyncSession, a: Album) -> Track | None:
    return (await s.execute(select(Track).where(Track.album_id == a.id, Track.path.is_not(None)).limit(1))).scalar_one_or_none()


async def tracks_with_file(s: AsyncSession, a: Album) -> list[Track]:
    return list((await s.execute(
        select(Track).where(Track.album_id == a.id, Track.path.is_not(None))
        .order_by(Track.disc_no, Track.track_no, Track.id)
    )).scalars())


async def catalog_cover_url(s: AsyncSession, album_id: int) -> str | None:
    """Fallback catalog artwork URL linked to a library album when local files have no cover."""
    snapshots = list(await s.scalars(
        select(CatalogRelease.album_json)
        .where(CatalogRelease.album_id == album_id, CatalogRelease.album_json.is_not(None))
        .order_by(CatalogRelease.id.desc())
    ))
    snapshots.extend(await s.scalars(
        select(CatalogReleaseRef.album_json)
        .join(CatalogRelease, CatalogRelease.id == CatalogReleaseRef.release_id)
        .where(CatalogRelease.album_id == album_id, CatalogReleaseRef.album_json.is_not(None))
        .order_by(CatalogRelease.id.desc(), CatalogReleaseRef.ref.desc())
    ))
    for snap in snapshots:
        if isinstance(snap, dict) and (url := snap.get("cover_url") or snap.get("cover_small_url")):
            return str(url)
    return None


async def named_by_catalog(s: AsyncSession, a: Album) -> bool:
    """A catalog's record of the release the registry ties to the album (it keeps one of an album of one's own too,
    with no record), or a name a catalog gave it."""
    return bool(await s.scalar(
        select(CatalogReleaseRef.ref).join(CatalogRelease, CatalogRelease.id == CatalogReleaseRef.release_id)
        .where(CatalogRelease.album_id == a.id).limit(1))) or bool(await s.scalar(
        select(AlbumName.id).where(AlbumName.album_id == a.id, AlbumName.source == "catalog").limit(1)))


async def song_of_catalog_album(s: AsyncSession, ref: str) -> str | None:
    """A Navidrome song of the library's album a catalog release is (works for all catalogs via `CatalogReleaseRef`)."""
    if ref.startswith("lib:") and ref[4:].isdecimal():
        return (await s.execute(
            select(TrackFile.nd_song_id).join(Track, Track.id == TrackFile.track_id)
            .where(Track.album_id == int(ref[4:]), TrackFile.main.is_(True), TrackFile.nd_song_id.is_not(None)).limit(1)
        )).scalar_one_or_none()
    if (rel := await release_registry.by_address(s, ref)) is not None:
        root = await release_registry.primary(s, rel)
        if root.album_id is not None:
            song = (await s.execute(
                select(TrackFile.nd_song_id).join(Track, Track.id == TrackFile.track_id)
                .where(Track.album_id == root.album_id, TrackFile.main.is_(True), TrackFile.nd_song_id.is_not(None)).limit(1)
            )).scalar_one_or_none()
            if song is not None:
                return song
    if ":" in ref:
        src, id_ = split_ref(ref)
        if src == "dz":
            return (await s.execute(
                select(TrackFile.nd_song_id).join(Track, Track.id == TrackFile.track_id)
                .join(Album, Album.id == Track.album_id)
                .where(TrackFile.main.is_(True), TrackFile.nd_song_id.is_not(None), Album.deezer_album_id == id_).limit(1)
            )).scalar_one_or_none()
    return None
