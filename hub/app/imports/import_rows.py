"""What the screen of a transfer lists: its rows in the service's order, and the downloads of it under way."""

from __future__ import annotations

from sqlalchemy import case, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.imports.import_state import item_out
from app.imports.schemas import ImportActivityOut, ImportDownloadActivityOut, ImportItemsOut
from app.jobs.download_items import IN_WORK
from app.models.accounts import User
from app.models.downloads import DownloadItem
from app.models.imports import Import, ImportCollection, ImportItem
from app.models.library import Track
from app.models.system import Job

ACTIVITY_LIMIT = 30  # running downloads are a few (the workers); saved files wait for one Navidrome scan


async def of_user(s: AsyncSession, user: User) -> list[Import]:
    return list((await s.execute(select(Import).where(Import.user_id == user.id).order_by(Import.id.desc()))).scalars())


async def activity(s: AsyncSession, imp: Import) -> ImportActivityOut:
    """What the transfer is doing right now (`ACTIVITY_LIMIT` of it), running downloads ahead of saved files."""
    item = DownloadItem
    query = item.query_json["query"]
    running = select(Job.id).where(
        Job.kind == "download_item", Job.status == "running", Job.payload_json["item_id"].as_integer() == item.id,
    ).exists()
    rows = (await s.execute(select(
        item.id, query["title"].as_string(), query["artist"].as_string(),
        func.coalesce(item.query_json["meta"]["cover_url"].as_string(),
                      item.chosen_candidate_json["cover_url"].as_string()),
        item.status, item.progress, item.provider, item.search_sources_json, item.track_id.is_not(None),
        func.count().over(),
    ).where(
        item.user_id == imp.user_id, item.import_id == imp.id,
        item.status.in_(IN_WORK), running | ((item.status == "importing") & item.track_id.is_not(None)),
    ).order_by(case((item.status == "importing", 1), else_=0), item.id).limit(ACTIVITY_LIMIT))).all()
    return ImportActivityOut(items=[
        ImportDownloadActivityOut(id=id_, title=title or "", artist=artist or "", cover_url=cover,
                                  status=status, progress=progress or 0, provider=provider, file_saved=saved,
                                  searching=[source for source, state in (sources or {}).items() if state == "searching"])
        for id_, title, artist, cover, status, progress, provider, sources, saved, _ in rows
    ], more=(rows[0][-1] - len(rows)) if rows else 0)


async def items(s: AsyncSession, imp: Import, *, collection_id: int | None, status: str | None, match: str | None,
                offset: int, limit: int) -> ImportItemsOut:
    """Rows in the service's order; `status`/`match` — comma-separated filters."""
    q = (select(ImportItem, ImportCollection.kind)
         .join(ImportCollection, ImportCollection.id == ImportItem.collection_id)
         .where(ImportItem.import_id == imp.id))
    if collection_id is not None:
        q = q.where(ImportItem.collection_id == collection_id)
    if status:
        q = q.where(ImportItem.status.in_([x.strip() for x in status.split(",") if x.strip()]))
    if match:
        q = q.where(ImportItem.match.in_([x.strip() for x in match.split(",") if x.strip()]))
    total = (await s.execute(select(func.count()).select_from(q.subquery()))).scalar_one()
    rows = (await s.execute(q.order_by(ImportCollection.position, ImportItem.position)
                            .offset(offset).limit(limit))).all()
    track_ids = {it.track_id for it, _ in rows if it.track_id}
    songs = dict((await s.execute(select(Track.id, Track.nd_song_id).where(Track.id.in_(track_ids)))).all()) \
        if track_ids else {}
    dl_ids = {it.download_item_id for it, _ in rows if it.download_item_id}
    dls = {d.id: d for d in (await s.execute(select(DownloadItem).where(DownloadItem.id.in_(dl_ids)))).scalars()} \
        if dl_ids else {}
    return ImportItemsOut(total=total, items=[
        item_out(it, kind, songs.get(it.track_id), dls.get(it.download_item_id)) for it, kind in rows])
