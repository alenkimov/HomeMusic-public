"""An import's rows and the Hub's tracks they stand for: the catalog's record a row was matched with, the track of a
row, a service's like taken back."""

from __future__ import annotations

import logging

from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.catalog.models import CATALOGS, STREAMING_CATALOGS, CatalogTrack
from app.catalog.schemas import TrackOut
from app.catalog.track_records import remembered_track
from app.imports.resolve import track_query
from app.library import catalog_tracks
from app.library import tracks as registry
from app.models.downloads import DownloadItem
from app.models.imports import Import, ImportCollection, ImportItem
from app.models.library import Track

log = logging.getLogger(__name__)


async def catalog_of(it: ImportItem) -> CatalogTrack | None:
    if not it.ref or it.ref.partition(":")[0] not in STREAMING_CATALOGS:
        return None
    record = (it.raw_json or {}).get("catalog")
    if isinstance(record, dict) and record.get("ref") == it.ref:
        try:
            return CatalogTrack.model_validate(record)
        except ValidationError:
            log.warning("import item %s has invalid catalog metadata for %s", it.id, it.ref)
    return await remembered_track(it.ref)


async def track_of(s: AsyncSession, it: ImportItem, user_id: int) -> Track | None:
    """The Hub's track of an import's row: the track of the catalog track the row was matched with, made if the Hub
    has none. It is named as the catalog names it, by the record kept when the row was matched. Where no record was
    kept (a match of older days), the track is named as the service called the song until the catalog is asked
    (`fill_catalog`): the service's words are not the catalog's and are not kept as such. The catalog is not asked
    here — rows are gone through by the hundred, inside a transaction. A row the catalog does not know is the track
    known by its name alone (`tracks.by_name`). None: a row not matched yet, or one that says nothing of its song."""

    if it.track_id and (track := await s.get(Track, it.track_id)) is not None:
        return track
    src, _, ident = (it.ref or "").partition(":")
    if src not in CATALOGS or not ident:
        raw = it.raw_json or {}
        if it.match != "not_found" or not raw.get("title"):
            return None
        q = track_query(raw)
        return await registry.by_name(s, artist=q.artist, title=q.title, album=q.album, duration_s=q.duration_s,
                                      isrc=q.isrc, user_id=user_id, credited=raw.get("artists"))
    if (cat := await catalog_of(it)) is not None:
        return await catalog_tracks.of_catalog(s, cat, user_id=user_id)
    if (track := await registry.by_ref(s, it.ref)) is not None:
        return track
    raw = it.raw_json or {}
    if not raw.get("title"):
        return None
    said = CatalogTrack(ref=it.ref, source=src, id=ident, title=raw["title"], artist=raw.get("artist") or "",
                        artists=raw.get("artists") or [], album_title=raw.get("album"),
                        duration_s=raw.get("duration_s"), isrc=raw.get("isrc"), cover_url=raw.get("cover_url"),
                        cover_small_url=raw.get("cover_url"))
    return await catalog_tracks.of_catalog(s, said, user_id=user_id, word=src != "dz")


def user_likes(user_id: int):
    return (select(ImportItem).join(ImportCollection, ImportCollection.id == ImportItem.collection_id)
            .join(Import, Import.id == ImportItem.import_id)
            .where(Import.user_id == user_id, ImportCollection.kind == "likes", ImportCollection.selected.is_(True),
                   Import.status.in_(("running", "paused", "done")), ImportItem.ref.is_not(None)))


async def unlike_refs(s: AsyncSession, user_id: int, refs: list[str]) -> None:
    """♥ taken off a track liked in another service: it is no longer liked nor downloaded for that."""
    for it in (await s.execute(user_likes(user_id).where(ImportItem.ref.in_(refs),
                                                          ImportItem.status.in_(("waiting", "queued"))))).scalars():
        if it.download_item_id:
            dl = await s.get(DownloadItem, it.download_item_id)
            if dl is not None and dl.status == "queued" and not (dl.query_json or {}).get("requested"):
                dl.status = "cancelled"
        it.status = "skipped"
    await s.flush()


def user_rows(user_id: int):
    return (select(ImportItem, Import.source)
            .join(Import, Import.id == ImportItem.import_id)
            .join(ImportCollection, ImportCollection.id == ImportItem.collection_id)
            .where(Import.user_id == user_id, ImportCollection.selected.is_(True),
                   ImportCollection.kind.in_(("playlist", "likes")), ImportItem.status != "skipped"))


async def mark_unavailable(s: AsyncSession, user_id: int, tracks: list[TrackOut]) -> None:
    """A track without a file a transfer of the user's did not find a file of: not to be had (`unfound`)."""
    failed = await unfound(s, user_id, {t.library_track_id for t in tracks if t.library_track_id is not None})
    for track in tracks:
        if not track.owned and track.library_track_id in failed:
            track.unavailable = True


async def unfound(s: AsyncSession, user_id: int, ids: set[int]) -> set[int]:
    """The tracks a transfer of the user's did not find a file of. (Its matches to look over are questions of
    «Наведение порядка»: `app.tidy.kinds`, «import_match».)"""
    if not ids:
        return set()
    return set((await s.execute(user_rows(user_id).with_only_columns(ImportItem.track_id).where(
        ImportItem.track_id.in_(ids), ImportItem.status == "failed"))).scalars())
