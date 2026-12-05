"""What a listener's transfers say of the tracks: a probable match to look over (a question of «Наведение порядка»,
`pending`), a song no file was found of (`unfound`)."""

import re

from sqlalchemy import func, literal, select, update
from sqlalchemy.dialects.postgresql import JSONB, insert
from sqlalchemy.ext.asyncio import AsyncSession

from app import playlists
from app.catalog.models import CatalogTrack
from app.favorites_liked import project_liked
from app.imports.import_state import PLAYLIST_UPDATE_LOCK, enqueue_once
from app.imports.resolve import Resolution, _remember, track_query
from app.imports.row_tracks import user_rows
from app.library import catalog_tracks, tracks
from app.library.owned import ACTIVE_STATUSES
from app.models.base import utcnow
from app.models.downloads import DownloadItem
from app.models.imports import Import, ImportCollection, ImportItem
from app.models.library import TrackApart
from app.playlists_mirror import enqueue_mirror
from app.tidy.recheck import request as check_recordings

_REVIEWABLE = ("done", "waiting", "failed")


async def acknowledge(s: AsyncSession, user_id: int, item_id: int, *, track_id: int | None = None) -> list[int]:
    """Remember a decision for this song from the same service across all of the listener's imports. Returns the
    rows marked (none: no such match to look over)."""

    query = user_rows(user_id).where(ImportItem.match == "probable", ImportItem.track_id.is_not(None))
    found = (await s.execute(query.where(ImportItem.id == item_id))).one_or_none()
    if found is None:
        return []
    item, source = found
    if track_id is not None and item.track_id != track_id:
        return []
    same = list((await s.execute(query.with_only_columns(ImportItem.id).where(
        Import.source == source, ImportItem.external_id == item.external_id,
        ImportItem.track_id == item.track_id))).scalars())
    await s.execute(update(ImportItem).where(ImportItem.id.in_(same))
                    .values(raw_json=ImportItem.raw_json.concat(literal({"match_reviewed": True}, JSONB))))
    await check_recordings(s, {item.track_id})
    return same


async def unacknowledge(s: AsyncSession, item_ids: list[int]) -> None:
    """A confirmation taken back («Наведение порядка»: «Откатить»): the matches are to be looked over again."""
    if item_ids:
        await s.execute(update(ImportItem).where(ImportItem.id.in_(item_ids))
                        .values(raw_json=ImportItem.raw_json.op("-")("match_reviewed")))


async def separate(s: AsyncSession, user_id: int, item_id: int, old_id: int) -> int | None:
    """Keep the original import entry and the mistaken library track as separate recordings."""

    query = user_rows(user_id).where(ImportItem.match == "probable", ImportItem.track_id == old_id,
                                 ImportItem.status.in_(_REVIEWABLE),
                                 ImportItem.raw_json["match_reviewed"].as_boolean().is_(None))
    found = (await s.execute(query.where(ImportItem.id == item_id))).one_or_none()
    if found is None:
        return None
    original, source = found
    external_id = original.external_id
    related = query.where(Import.source == source, ImportItem.external_id == external_id)
    ids = set(await s.scalars(related.with_only_columns(ImportItem.import_id)))
    for import_id in sorted(ids):
        await s.execute(select(func.pg_advisory_xact_lock(PLAYLIST_UPDATE_LOCK, import_id)))
    rows = list(await s.scalars(related.with_for_update(of=ImportItem).execution_options(populate_existing=True)))
    if item_id not in {i.id for i in rows}:
        return None
    downloading = await s.scalar(select(DownloadItem.id).where(
        DownloadItem.id.in_([i.download_item_id for i in rows if i.download_item_id]),
        DownloadItem.status.in_(ACTIVE_STATUSES)).limit(1))
    if downloading is not None:
        raise ValueError("Дождитесь текущей загрузки и повторите")

    raw = original.raw_json or {}
    q = track_query(raw)
    record = raw.get("catalog")
    if not record and source == "spotify" and re.fullmatch(r"[A-Za-z0-9]{22}", external_id):
        record = {"source": "sp", "ref": f"sp:{external_id}", "id": external_id, "title": q.title,
                  "artist": raw.get("artist") or q.artist, "artists": raw.get("artists") or [],
                  "album_title": q.album, "duration_s": q.duration_s, "isrc": q.isrc,
                  "cover_url": raw.get("cover_url"), "spotify_id": external_id}
    target = None
    if record:
        cat = CatalogTrack.model_validate(record)
        hit = await tracks.by_ref(s, cat.ref)
        if hit is None or hit.id != old_id:
            target = await catalog_tracks.of_catalog(s, cat, user_id=user_id, exclude_id=old_id)
    if target is None:
        target = await tracks.by_name(s, artist=raw.get("artist") or q.artist, title=q.title, album=q.album,
                                      duration_s=q.duration_s, isrc=q.isrc, user_id=user_id, exclude_id=old_id)

    low, high = sorted((target.id, old_id))
    await s.execute(insert(TrackApart).values(low_id=low, high_id=high).on_conflict_do_nothing())
    await _remember(s, source, "track", external_id, Resolution("exact", f"lib:{target.id}", 1.0))
    for row in rows:
        row.track_id, row.ref, row.download_item_id = target.id, target.ref, None
        row.match, row.status, row.score = ("owned", "done", 1.0) if target.path else ("not_found", "failed", None)
    await s.flush()
    likes = False
    for cid in sorted({row.collection_id for row in rows}):
        coll = await s.get(ImportCollection, cid)
        likes |= coll.kind == "likes"
        if not coll.playlist_id or old_id not in (coll.given or []):
            continue
        playlist = await playlists.own(s, user_id, coll.playlist_id)
        if playlist is None:
            continue
        await playlists.lock(s, playlist.id)
        positions = {i.track_id: i for i, _ in await playlists.items(s, playlist.id)}
        keep_old = await s.scalar(select(ImportItem.id).where(
            ImportItem.collection_id == cid, ImportItem.track_id == old_id, ImportItem.status != "skipped").limit(1))
        if previous := positions.get(old_id):
            if keep_old is not None:
                await playlists.add(s, playlist, [target.id], at=previous.added_at)
            elif target.id in positions:
                await s.delete(previous)
            else:
                previous.track_id = target.id
            playlist.updated_at = utcnow()
            await enqueue_mirror(s, playlist.id)
        coll.given = list(dict.fromkeys([
            *(i for i in coll.given if i != old_id or keep_old is not None), target.id,
        ]))
    if likes:
        await project_liked(s, user_id)
    for import_id in sorted(ids):
        await enqueue_once(s, "import_playlists", import_id)
    await check_recordings(s, {old_id, target.id})
    return target.id


def pending():
    """The matches a transfer made that the listener has not looked over: probable ones, of a playlist or the likes
    taken over, with a track (whose ones: `Import.user_id`)."""
    return (_items_all().where(ImportItem.match == "probable", ImportItem.status.in_(_REVIEWABLE),
                               ImportItem.track_id.is_not(None),
                               ImportItem.raw_json["match_reviewed"].as_boolean().is_(None)))


def _items_all():
    return (select(ImportItem, Import.source, Import.user_id)
            .join(Import, Import.id == ImportItem.import_id)
            .join(ImportCollection, ImportCollection.id == ImportItem.collection_id)
            .where(ImportCollection.selected.is_(True), ImportCollection.kind.in_(("playlist", "likes")),
                   ImportItem.status != "skipped"))
