"""What a user asks to download: a batch of tracks (found files, catalog tracks, an album, an artist) and the
playlists they go into; a track already under way is joined, not downloaded twice."""

from __future__ import annotations

from fastapi import HTTPException
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app import listen, playlists
from app.catalog.models import split_ref
from app.events import bus
from app.jobs.download_items import item_links, item_out, item_ref
from app.jobs.nd_scan import create_items
from app.jobs.queue import enqueue
from app.jobs.schemas import (
    DownloadBatchOut,
    DownloadIn,
    DownloadTrackIn,
)
from app.library import tracks as registry
from app.library.files import main_of
from app.library.owned import ACTIVE_STATUSES, find_owned, quiet
from app.listen import state
from app.models.accounts import User
from app.models.downloads import DownloadBatch, DownloadItem
from app.models.system import Job
from app.playlists_mirror import into_playlists
from app.providers.base import TrackQuery


async def resolve_playlist(s: AsyncSession, user: User, playlist_id: str | None, new_name: str | None) -> str | None:
    """The playlist a download's tracks go into: the one named, or a new one of this name."""
    if playlist_id:
        return playlist_id
    if not new_name or not new_name.strip():
        return None
    return str((await playlists.create(s, user.id, new_name)).id)


async def join_active(s: AsyncSession, user: User, refs: list[str], *, playlists: list[str] | None = None) -> set[str]:
    """Catalog tracks this user is downloading already: no second download. An explicit download makes a quiet one
    (an import's, a mix's) a visible download that goes first in the queue from then on. `playlists`: the track goes
    into them too. Returns the joined refs."""
    if not refs:
        return set()

    items = (await s.execute(
        select(DownloadItem).where(DownloadItem.user_id == user.id, DownloadItem.status.in_(ACTIVE_STATUSES))
    )).scalars().all()
    joined: set[str] = set()
    changed: list[DownloadItem] = []
    for item in items:
        qj = dict(item.query_json or {})
        ref = item_ref(item)
        if ref not in refs or ref in joined:
            continue
        joined.add(ref)
        if playlists:
            track = await registry.by_ref(s, ref)
            if track is not None:
                await into_playlists(s, user.id, playlists, [track.id])
            else:  # a provider's file: it is a track once imported
                qj["playlists"] = list(dict.fromkeys([*(qj.get("playlists") or []), *playlists]))
                item.query_json = qj
        if not quiet(qj):
            continue
        qj["requested"] = True
        item.query_json = qj
        changed.append(item)
    if changed:
        await s.execute(update(Job).where(
            Job.kind == "download_item", Job.status == "queued", Job.priority < 0,
            Job.payload_json["item_id"].as_integer().in_([i.id for i in changed])).values(priority=0))
        await s.flush()
        links = await item_links(s, changed)
        for item in changed:
            bus.publish(user.id, "download", item_out(item, links=links[item.id]).model_dump(mode="json"))
    return joined


async def create_batch(
    s: AsyncSession, user: User, body: DownloadIn, *, origin: str, title: str | None = None
) -> DownloadBatchOut:
    playlist_id = await resolve_playlist(s, user, body.playlist_id, body.new_playlist_name)
    # every playlist asked for: the first is the batch's own, the rest only get the tracks
    playlists = list(dict.fromkeys(x for x in (playlist_id, *body.playlist_ids) if x))
    playlist_id = playlists[0] if playlists else None
    also = playlists[1:]
    track_refs = list(body.track_refs)
    joined = set() if body.force else await join_active(s, user, track_refs, playlists=playlists)
    track_refs = [r for r in track_refs if r not in joined]
    items = list(body.items)
    # a provider's file listened to in the player (Files tab of the search): the file itself, as if picked there
    for ref in [r for r in track_refs if state.is_file_ref(r)]:
        c = await listen.file_candidate(ref)
        if c is None:
            raise HTTPException(404, "Файл не найден: повторите поиск")
        items.append(DownloadTrackIn(artist=c.artist, title=c.title, duration_s=c.duration_s, explicit=c.explicit,
                                     candidate=c))
    track_refs = [r for r in track_refs if not state.is_file_ref(r)]
    batch = DownloadBatch(user_id=user.id, origin=origin, title=title or body.new_playlist_name,
                          target_playlist_id=playlist_id)
    s.add(batch)
    await s.flush()

    entries = []
    owned = 0
    for it in items:
        q = TrackQuery(artist=it.artist, title=it.title, album=it.album, duration_s=it.duration_s, isrc=it.isrc,
                       explicit=it.explicit, version=it.version)
        meta: dict = {}
        if it.catalog_ref:
            src, id_ = split_ref(it.catalog_ref)
            meta["track_ref"] = it.catalog_ref
            if src == "dz":
                meta["deezer_track_id"] = id_
        have = None if body.force else await find_owned(
            s, artist=q.artist, title=q.title, duration_s=q.duration_s, isrc=q.isrc,
            catalog_ref=meta.get("track_ref"))
        # a picked file the library has not got is downloaded next to the song's older version (`jobs.downloads`)
        file = await main_of(s, have.id) if have else None
        if have and (it.candidate is None or (file is not None and file.source_url == it.candidate.page_url)):
            owned += 1
        entries.append((q, meta, it.candidate))
    queued = await create_items(s, batch, entries, force=body.force, also_playlists=also)

    expanding = bool(track_refs or body.album_ref or body.artist_ref)
    if expanding:
        await enqueue(s, "expand_batch", {
            "batch_id": batch.id,
            "track_refs": track_refs,
            "album_refs": [body.album_ref] if body.album_ref else [],
            "artist_ref": body.artist_ref,
            "record_types": body.record_types,
            "force": body.force,
            "also_playlists": also,
        })
    return DownloadBatchOut(batch_id=batch.id, queued=queued + len(joined), already_owned=owned, playlist_id=playlist_id,
                            expanding=expanding)
