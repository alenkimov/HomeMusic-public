"""An import's state as the screen sees it — its numbers, its collections, its jobs — and the events it sends."""

from __future__ import annotations

import asyncio
import logging
import shutil
from collections.abc import Sequence
from datetime import timedelta
from typing import Any

from sqlalchemy import case, delete, func, insert, literal, select
from sqlalchemy.ext.asyncio import AsyncSession

from app import integrations, links
from app.config import get_settings
from app.db import session_scope
from app.events import bus
from app.favorites_liked import project_liked
from app.imports import apply
from app.imports.schemas import (
    ImportAuthOut,
    ImportCollectionOut,
    ImportDestinationOut,
    ImportFetchOut,
    ImportItemOut,
    ImportOut,
    ImportStatsOut,
)
from app.imports.sources.base import ITEM_KIND
from app.jobs.queue import PRIORITY_IMPORT, PermanentError, RetryLater, enqueue, notify
from app.models.base import utcnow
from app.models.downloads import DownloadItem
from app.models.imports import Import, ImportCollection, ImportItem
from app.models.playlists import Playlist
from app.models.system import Job

log = logging.getLogger(__name__)


RESOLVE_BATCH = 50


RESOLVE_CONCURRENCY = 4


# What the user waits for on the screen — a sign-in being confirmed, the collection being read — is no background
# work: it is not queued behind the downloads of a transfer (somebody else's, thousands of them) but goes at once.
PRIORITY_ASKED = 0


PRIORITY_LIKES = PRIORITY_IMPORT + 1  # ahead of the transfer's downloads, still background work


PLAYLISTS_DELAY_S = 30  # playlists are rewritten at most this often while downloads come in


FINISH_RECHECK_S = 120


PLAYLIST_UPDATE_LOCK = 7013425


BYTES_PER_S = 40_000  # 320 kbps


DEFAULT_DURATION_S = 240


# matching and downloading order: playlists, then likes (newest first), albums, artists; dislikes are only kept
KIND_ORDER = {"playlist": 0, "likes": 1, "albums": 2, "artists": 3, "dislikes": 4}


TRACK_KINDS = ("likes", "playlist")


ACTIVE = ("auth", "fetching", "running")


def _free_bytes() -> int | None:
    try:
        return shutil.disk_usage(get_settings().music_root).free
    except OSError:
        return None


async def stats(s: AsyncSession, imp: Import, colls: list[ImportCollection]) -> ImportStatsOut:
    selected = {c.id for c in colls if c.selected and c.kind in TRACK_KINDS}
    # of what the service said of a track only its length is needed here: not the whole of it, row by row
    rows = (await s.execute(
        select(ImportItem.collection_id, ImportItem.external_id, ImportItem.match, ImportItem.status,
               ImportItem.raw_json["duration_s"].as_float())
        .where(ImportItem.import_id == imp.id))).all()
    out = ImportStatsOut(free_bytes=_free_bytes())
    tracks: dict[str, tuple[str | None, str, float | None]] = {}
    for cid, ext, match, status, duration in rows:
        if cid in selected and status != "skipped":
            prev = tracks.get(ext)
            if prev is None or match == "owned":
                tracks[ext] = (match, status, duration)
    out.tracks = len(tracks)
    for match, status, duration in tracks.values():
        if match == "owned":
            out.owned += 1
            continue
        if status in ("done",):
            continue
        out.to_download += 1
        out.est_bytes += int((duration or DEFAULT_DURATION_S) * BYTES_PER_S)
        if status == "pending":
            out.pending += 1
        elif status == "waiting":
            out.waiting += 1
        if match == "exact":
            out.exact += 1
        elif match == "probable":
            out.probable += 1
        elif match == "not_found":
            out.not_found += 1
    for status, n in (await s.execute(
        select(DownloadItem.status, func.count(DownloadItem.id))
        .where(DownloadItem.import_id == imp.id)
        .group_by(DownloadItem.status))).all():
        if status == "done":
            out.done += n
        elif status in ("failed", "needs_review", "cancelled"):
            out.failed += n
        else:
            out.downloading += n
    return out


async def _destinations(s: AsyncSession, imp: Import, colls: Sequence[ImportCollection]) -> list[ImportDestinationOut]:
    if imp.started_at is None:
        return []
    extra = (imp.options_json or {}).get("extra") or {}
    ids = [c.playlist_id for c in colls if c.selected and c.playlist_id is not None]
    ids.extend(int(pid) for pid in extra.get("playlist_ids") or [] if str(pid).isdigit())
    targets = []
    if ids:
        names = dict((await s.execute(select(Playlist.id, Playlist.name).where(
            Playlist.user_id == imp.user_id, Playlist.kind == "user", Playlist.id.in_(ids)))).all())
        targets.extend(ImportDestinationOut(name=names[pid], playlist_id=str(pid))
                       for pid in dict.fromkeys(ids) if pid in names)
    if extra.get("star") or any(c.selected and c.kind == "likes" for c in colls):
        targets.append(ImportDestinationOut(name="Любимое"))
    return targets


def display_title(imp: Import, colls: list[ImportCollection]) -> str | None:
    """What a transfer is called after its service: the account, or the collection a link or Spotify gave."""
    if imp.method == "link" or (imp.source == "spotify" and imp.method == "saved"):
        return next((c.title for c in sorted(colls, key=lambda c: c.position) if c.kind in TRACK_KINDS and c.title),
                    imp.account)
    return imp.account


async def import_out(s: AsyncSession, imp: Import) -> ImportOut:
    colls = (await s.execute(select(ImportCollection).where(ImportCollection.import_id == imp.id)
                             .order_by(ImportCollection.position))).scalars().all()
    counts: dict[int, tuple[int, int]] = {}
    for cid, n, owned in (await s.execute(
        select(ImportItem.collection_id, func.count(ImportItem.id),
               func.sum(case((ImportItem.match == "owned", 1), else_=0)))
        .where(ImportItem.import_id == imp.id, ImportItem.status != "skipped")
        .group_by(ImportItem.collection_id))).all():
        counts[cid] = (n, int(owned or 0))
    auth = None
    a = imp.auth_json or {}
    if imp.status == "auth" and a.get("user_code"):
        auth = ImportAuthOut(user_code=a["user_code"], verification_url=a["verification_url"],
                             expires_at=a["expires_at"])
    elif imp.status == "auth" and a.get("kind"):
        auth = ImportAuthOut(kind=a["kind"], hint=a.get("hint"), wrong=bool(a.get("wrong")),
                             verification_url=a.get("verification_url") or "", expires_at=a["expires_at"])
    title = display_title(imp, list(colls))
    has_token = imp.connection_id is not None
    fetch = await _fetch_state(s, imp) if imp.status == "fetching" else None
    return ImportOut(
        id=imp.id, source=imp.source, title=title, status=imp.status, mode=imp.mode, account=imp.account,
        has_token=has_token, keep_token=imp.keep_token, can_sync=has_token or imp.method in ("profile", "link"),
        download_albums=bool((imp.options_json or {}).get("download_albums")), auth=auth, fetch=fetch, error=imp.error,
        stats=await stats(s, imp, list(colls)),
        collections=[ImportCollectionOut(id=c.id, kind=c.kind, title=c.title, selected=c.selected,
                                         count=counts.get(c.id, (0, 0))[0], owned=counts.get(c.id, (0, 0))[1],
                                         cover_url=c.cover_url, playlist_id=str(c.playlist_id) if c.playlist_id else None) for c in colls],
        destinations=await _destinations(s, imp, colls),
        created_at=imp.created_at, started_at=imp.started_at, finished_at=imp.finished_at,
    )


async def _fetch_state(s: AsyncSession, imp: Import) -> ImportFetchOut | None:
    """The job reading the collection: waiting, being read, or waiting to try again after a failure."""
    job = await s.scalar(select(Job).where(Job.kind == "import_fetch", Job.status.in_(("queued", "running")),
                                           Job.payload_json["import_id"].as_integer() == imp.id)
                         .order_by(Job.id.desc()).limit(1))
    if job is None:
        return None
    error = (job.last_error or "").split("\n", 1)[0] or None
    if job.status == "running":
        return ImportFetchOut(state="running", attempt=job.attempts, max_attempts=job.max_attempts,
                              since=job.locked_at or job.updated_at, last_error=error)
    return ImportFetchOut(state="retrying" if job.attempts else "queued", attempt=job.attempts,
                          max_attempts=job.max_attempts, since=job.updated_at if job.attempts else job.created_at,
                          last_error=error, next_at=job.run_after if job.attempts else None)


def item_out(it: ImportItem, kind: str, nd_song_id: str | None = None, dl: DownloadItem | None = None) -> ImportItemOut:
    raw = it.raw_json or {}
    return ImportItemOut(
        id=it.id, collection_id=it.collection_id, position=it.position, kind=ITEM_KIND.get(kind, "track"),
        artist=raw.get("artist") or raw.get("name") or "", title=raw.get("title") or raw.get("name") or "",
        album=raw.get("album"), duration_s=raw.get("duration_s"), cover_url=raw.get("cover_url"), ref=it.ref,
        match=it.match, score=it.score, status=it.status, nd_song_id=nd_song_id,
        track_id=it.track_id if ITEM_KIND.get(kind, "track") == "track" else None, download_item_id=it.download_item_id,
        download_status=dl.status if dl else None, error=dl.error if dl else None,
    )


def publish(imp: Import) -> None:
    bus.publish(imp.user_id, "import", {"id": imp.id, "status": imp.status})


async def set_status(import_id: int, status: str, **fields: Any) -> Import | None:
    async with session_scope() as s:
        imp = await s.get(Import, import_id)
        if imp is None:
            return None
        imp.status = status
        for k, v in fields.items():
            setattr(imp, k, v)
    publish(imp)
    return imp


async def enqueue_once(s: AsyncSession, kind: str, import_id: int, *, delay_s: float = 0,
                       priority: int = PRIORITY_IMPORT) -> None:
    """One queued job of this kind per import (a batch of downloads coming in asks for one rewrite)."""
    pending = (await s.execute(
        select(Job).where(Job.kind == kind, Job.status == "queued",
                          Job.payload_json["import_id"].as_integer() == import_id).limit(1)
    )).scalar_one_or_none()
    if pending is None:
        await enqueue(s, kind, {"import_id": import_id}, delay_s=delay_s, priority=priority)
    elif pending.priority < priority:
        pending.priority = priority


def _active_transfer_jobs(import_id=Import.id):
    return select(Job.id).where(Job.kind.in_(("import_fetch", "import_resolve", "import_finish")),
                                Job.status.in_(("queued", "running")),
                                Job.payload_json["import_id"].as_integer() == import_id).exists()


async def set_paused(s: AsyncSession, imp: Import, paused: bool) -> None:
    if imp.status not in ("running", "paused"):
        raise PermanentError("Пауза доступна только для запущенного переноса")
    imp.status = "paused" if paused else "running"
    if not paused and not await s.scalar(select(_active_transfer_jobs(imp.id))):
        await enqueue(s, "import_resolve", {"import_id": imp.id}, priority=PRIORITY_IMPORT)


async def _running_transfer(s: AsyncSession, import_id: int, *, lock: bool = False) -> Import | None:
    imp = await s.get(Import, import_id, with_for_update={"key_share": True} if lock else None)
    if imp is not None and imp.status == "paused":
        # A worker claimed this job before the pause. Put it back for the next resume.
        raise RetryLater(0, "transfer paused")
    return imp if imp is not None and imp.status == "running" else None


async def resume_orphaned() -> int:
    """Repair a running transfer whose matching or finishing chain was interrupted."""
    # Select and insert in one statement so a concurrent worker cannot advance the chain between them.
    orphaned = (
        select(
            literal("import_resolve"),
            func.jsonb_build_object("import_id", Import.id),
            literal(PRIORITY_IMPORT),
            literal(utcnow()),
            literal(get_settings().cfg.jobs.max_attempts),
        )
        .where(Import.status == "running", ~_active_transfer_jobs())
        .with_for_update(of=Import, skip_locked=True)
    )
    async with session_scope() as s:
        recovered = list(await s.scalars(insert(Job).from_select(
            ["kind", "payload_json", "priority", "run_after", "max_attempts"], orphaned,
        ).returning(Job.id)))
    if recovered:
        notify()
    return len(recovered)


async def recovery_loop() -> None:
    while True:
        await asyncio.sleep(60)
        try:
            if n := await resume_orphaned():
                log.info("resumed %s interrupted transfers", n)
        except Exception:
            log.exception("checking for interrupted transfers failed")
        try:
            if n := await drop_failed_attempts():
                log.info("let go %s transfers that failed before they started", n)
        except Exception:
            log.exception("letting go failed transfers failed")


FAILED_KEPT_S = 15 * 60  # a sign-in or a reading that failed before anything was moved: shown so long, then gone


async def drop_failed_attempts() -> int:
    """Imports that failed before they started (a sign-in refused or expired, a collection not read) leave: they
    moved nothing, and «Начать заново» is the service's own page."""
    async with session_scope() as s:
        old = list(await s.scalars(select(Import).where(
            Import.status == "failed", Import.started_at.is_(None),
            Import.updated_at < utcnow() - timedelta(seconds=FAILED_KEPT_S))))
        for imp in old:
            await remove(s, imp)
    return len(old)


async def remove(s: AsyncSession, imp: Import) -> None:
    """The import and its rows go; the music, the ♥ and the playlists stay. Its queued downloads are cancelled."""

    has_likes = await s.scalar(select(ImportCollection.id).where(
        ImportCollection.import_id == imp.id, ImportCollection.kind == "likes",
        ImportCollection.selected.is_(True)).limit(1))
    if imp.started_at is not None and has_likes is not None:
        await project_liked(s, imp.user_id, preserve_import_id=imp.id)
    await apply.cancel_downloads(s, imp)
    await integrations.release_import(s, imp)
    await links.collect(s)  # the service ids of its tracks stay with the tracks
    await s.execute(delete(ImportItem).where(ImportItem.import_id == imp.id))
    await s.execute(delete(ImportCollection).where(ImportCollection.import_id == imp.id))
    await s.delete(imp)
