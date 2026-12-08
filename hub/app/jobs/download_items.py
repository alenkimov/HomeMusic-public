"""A download's items: their states, the steps each journal keeps, and how an item is shown."""

from __future__ import annotations

import logging
from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import session_scope
from app.events import bus
from app.imports.core import reconcile_filed
from app.jobs.queue import notify
from app.jobs.schemas import DownloadItemOut
from app.library.owned import origin, quiet
from app.mixes.core import downloads_changed
from app.models.base import utcnow
from app.models.downloads import DownloadBatch, DownloadItem
from app.models.library import Track
from app.models.plays import PlayEvent
from app.playlists_mirror import into_playlists
from app.providers.base import Candidate, file_ref

log = logging.getLogger(__name__)


TERMINAL = ("done", "failed", "cancelled", "needs_review")


IN_WORK = ("searching", "downloading", "tagging", "importing")  # a step of a download under way


FAILED = ("failed", "needs_review")


USER_FLAGS = ("requested", "playlists")  # what a request that joins a download under way may set on it


MAX_SHOWN = 15  # candidates kept on the item for the user to pick from


MAX_SHOWN_REUPLOADS = 5


SCAN_PASSES = 3  # more Navidrome scans after one that left tracks unlinked


MAYBE_CENSORED = "Возможна цензура: копий без цензуры не нашлось"


async def item_links(s: AsyncSession, items: list[DownloadItem]) -> dict[int, tuple[str | None, str | None]]:
    """item id -> (Navidrome song id, batch target playlist id) for `item_out`."""
    track_ids = {i.track_id for i in items if i.track_id}
    batch_ids = {i.batch_id for i in items}
    songs = dict((await s.execute(select(Track.id, Track.nd_song_id).where(Track.id.in_(track_ids)))).all())         if track_ids else {}
    playlists = dict((await s.execute(
        select(DownloadBatch.id, DownloadBatch.target_playlist_id).where(DownloadBatch.id.in_(batch_ids)))).all())         if batch_ids else {}
    return {i.id: (songs.get(i.track_id), playlists.get(i.batch_id)) for i in items}


def item_out(item: DownloadItem, *, detail: bool = False,
             links: tuple[str | None, str | None] = (None, None)) -> DownloadItemOut:
    q = (item.query_json or {}).get("query", {})
    meta = (item.query_json or {}).get("meta") or {}
    return DownloadItemOut(
        id=item.id,
        batch_id=item.batch_id,
        status=item.status,
        progress=item.progress or 0,
        artist=q.get("artist", ""),
        title=q.get("title", ""),
        album=meta.get("album") or q.get("album"),
        duration_s=q.get("duration_s"),
        provider=item.provider,
        error=item.error, error_kind=item.error_kind,
        warnings=item.warnings or [],
        track_id=item.track_id,
        attach_to_track_id=meta.get("track_id"),
        nd_song_id=links[0],
        playlist_id=links[1],
        track_ref=item_ref(item),
        quiet=quiet(item.query_json),
        origin=origin(item.query_json),
        import_id=item.import_id,
        candidates=[Candidate(**c) for c in item.candidates_json or []] if detail else None,
        log=list(item.log_json or []) if detail else None,
        chosen=Candidate(**item.chosen_candidate_json) if item.chosen_candidate_json else None,
        hidden=bool(item.hidden),
        created_at=item.created_at,
        updated_at=item.updated_at,
    )


def item_ref(item: DownloadItem) -> str | None:
    """The catalog track the item was made from, or the provider's file it downloads (a `file_ref`)."""
    if ref := ((item.query_json or {}).get("meta") or {}).get("track_ref"):
        return ref
    c = item.chosen_candidate_json
    return file_ref(c["provider"], c["provider_id"]) if c else None


LOG_MAX = 120  # steps a download keeps (a retried one starts no new journal: the old steps say why)


ORIGINS = {"import": " из импорта", "mix": " из микса", "wave": " из волны", "assistant": " от ассистента",
           "upgrade": " — поиск лучшего файла", "grey": " — автопоиск для серого трека"}


async def step(item_id: int, kind: str, text: str, cand: Candidate | None = None, *,
               failed_provider: str | None = None) -> None:
    """One more line of the download's journal. `kind`: info, ok, warn or bad; `cand`: the file the line is about."""
    line: dict[str, Any] = {"t": utcnow().isoformat(), "kind": kind, "text": text}
    if failed_provider is not None:
        line["failed_provider"] = failed_provider
    if cand is not None:
        line["cand"] = {"artist": cand.artist, "title": cand.title, "provider": cand.provider,
                        "bitrate_kbps": cand.bitrate_kbps, "duration_s": cand.duration_s, "page_url": cand.page_url}
    async with session_scope() as s:
        item = await s.get(DownloadItem, item_id)
        if item is not None:
            item.log_json = [*(item.log_json or []), line][-LOG_MAX:]


def files_word(n: int) -> str:
    form = "файл" if n % 10 == 1 and n % 100 != 11 else "файла" if n % 10 in (2, 3, 4) and n % 100 not in (12, 13, 14) else "файлов"
    return f"{n} {form}" if n else "ничего"


def _mmss(seconds: int | None) -> str:
    return f", {seconds // 60}:{seconds % 60:02d}" if seconds else ""


async def update_item(item_id: int, **fields: Any) -> DownloadItem | None:
    resolved = []
    async with session_scope() as s:
        item = await s.get(DownloadItem, item_id)
        if item is None:
            return None
        if "query_json" in fields:
            # an explicit download may have joined this item meanwhile (`download_requests.join_active`): the job's
            # copy of query_json predates it
            cur = item.query_json or {}
            fields["query_json"] = {**fields["query_json"], **{k: cur[k] for k in USER_FLAGS if k in cur}}
        for k, v in fields.items():
            setattr(item, k, v)
        if fields.get("track_id") and (ref := item_ref(item)):
            # what was listened to or liked under the name the download was asked by — a catalog track the library
            # had under another name, a provider's file — is this track's from now on
            await s.execute(update(PlayEvent).where(
                PlayEvent.track_id.is_(None), PlayEvent.target_type == "track", PlayEvent.ref == ref)
                .values(track_id=item.track_id))
        if fields.get("track_id") and (item.query_json or {}).get("playlists"):
            # a provider's file asked for with playlists: it is a track now, and goes into them
            await into_playlists(s, item.user_id, item.query_json["playlists"], [item.track_id])
        await s.flush()
        await s.refresh(item)
        if "status" in fields and item.import_id is not None and item.status in ("failed", "needs_review"):
            resolved = await reconcile_filed(s, download_id=item.id)
        if "status" in fields and item.status in TERMINAL:
            await mixes_done(s, [item])
        links = (await item_links(s, [item]))[item.id]
    if resolved:
        notify()
    bus.publish(item.user_id, "download", item_out(item, links=links).model_dump(mode="json"))
    return item


async def mixes_done(s: AsyncSession, items: list[DownloadItem]) -> None:
    if any((i.query_json or {}).get("mix") for i in items):
        await downloads_changed(s, items)


async def with_steps(s: AsyncSession, ids: set[int]) -> set[int]:
    """Of these downloads, the ones whose journal of steps has something in it."""
    if not ids:
        return set()
    return set((await s.execute(select(DownloadItem.id).where(
        DownloadItem.id.in_(ids), func.jsonb_array_length(DownloadItem.log_json) > 0))).scalars())
