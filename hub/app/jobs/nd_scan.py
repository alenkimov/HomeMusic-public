"""Navidrome's scan of what came in: the new files linked to their songs, downloads completed, the
tracks put into the playlists they were asked for."""

from __future__ import annotations

import logging
import unicodedata
from datetime import date
from pathlib import PurePosixPath
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.catalog import artist_page
from app.catalog.identity import edition_version
from app.catalog.merged_records import combined_track
from app.catalog.models import CATALOGS, CatalogNotFound, CatalogTrack
from app.catalog.track_records import remembered_track
from app.config import get_settings
from app.db import session_scope
from app.errors import EXTERNAL_ERRORS
from app.events import bus
from app.favorites_navidrome import deliver_pending
from app.imports.core import downloads_done, reconcile_filed
from app.jobs.download_items import SCAN_PASSES, item_links, item_out, mixes_done
from app.jobs.download_meta import (
    get_catalog_album,
    meta_from_catalog,
    query_from_track,
)
from app.jobs.queue import PermanentError, enqueue, handler, notify
from app.jobs.scan_schedule import enqueue_scan
from app.library import cards as library_cards
from app.library import catalog_tracks, files
from app.library import songs as library_songs
from app.library.layout import library_abs, lock_library, same_file
from app.library.navidrome import admin_client
from app.library.owned import find_owned
from app.lyrics.service import enqueue_scan_once
from app.models.downloads import DownloadBatch, DownloadItem
from app.models.library import Track, TrackFile
from app.models.system import Job
from app.playlists_mirror import enqueue_stale, into_playlists
from app.plays import attach_tracks
from app.providers.base import Candidate, TrackQuery
from app.services import svc

log = logging.getLogger(__name__)


@handler("nd_scan")
async def handle_scan(job: Job) -> None:
    nd = admin_client()
    try:
        await nd.scan_and_wait(poll_s=get_settings().nd_scan_poll_s)
        linked = await link_unlinked(nd)
    finally:
        await nd.aclose()
    log.info("navidrome scan done, linked %s tracks", linked)

    library_songs.forget()  # Navidrome has new songs: lists are drawn from a fresh look at it
    library_cards.wake()
    async with session_scope() as s:
        await enqueue_stale(s)  # playlists whose tracks have got a file: their mirrors follow
    async with session_scope() as s:
        # new music: its lyrics are looked for in the background, so the player has them at once
        await enqueue_scan_once(s, delay_s=20)
        # items whose track is now visible in Navidrome are done
        rows = (
            await s.execute(
                select(DownloadItem, Track.nd_song_id)
                .join(Track, Track.id == DownloadItem.track_id)
                .where(DownloadItem.status == "importing")
            )
        ).all()
        done_items = []
        for item, nd_id in rows:
            if nd_id:
                item.status = "done"
                done_items.append(item)
        await s.flush()

        await attach_tracks(s)  # what was listened to from the catalog is this track's history now
        await deliver_pending(s)
        await files.move_stars(s)  # a track whose main file changed: the ♥ on it moves to the new file's song
        await imports_done(s, done_items)
        await mixes_done(s, done_items)
        resolved = await reconcile_filed(s)
        done_items.extend(resolved)
        links = await item_links(s, done_items)
        still = (
            await s.execute(select(func.count()).select_from(TrackFile).where(TrackFile.nd_song_id.is_(None)))
        ).scalar_one()
    for item in done_items:
        bus.publish(item.user_id, "download", item_out(item, links=links[item.id]).model_dump(mode="json"))
    if resolved:
        notify()
    if not still:
        return
    # Navidrome may need another pass (file just landed while the scan was running) — a few, not forever: each pass is
    # a new job (its `attempts` start at 0), so the passes are counted in the payload. A file landing later enqueues
    # a scan of its own.
    passes = int((job.payload_json or {}).get("pass") or 0)
    if passes < SCAN_PASSES:
        async with session_scope() as s:
            await enqueue_scan(s, retry_pass=passes + 1, retry_priority=job.priority)
        notify()
    else:
        log.warning("navidrome scan: %s tracks still not found in Navidrome", still)


def _same_path(nd_path: str | None, rel: str) -> bool:
    """Compare the complete library-relative paths under the Navidrome and Hub mounts."""
    if not nd_path:
        return False
    reported, stored = PurePosixPath(nd_path), PurePosixPath(rel)
    if stored.is_absolute() or not stored.parts or ".." in reported.parts or ".." in stored.parts:
        return False
    if reported.is_absolute():
        try:
            reported = reported.relative_to(get_settings().navidrome_music_root)
        except ValueError:
            return False
    if reported == stored:
        return True
    # Different spellings can be distinct files on case-sensitive filesystems.
    return (_nfc(reported.as_posix()).casefold() == _nfc(stored.as_posix()).casefold()
            and same_file(library_abs(reported), library_abs(stored)))


async def link_unlinked(nd) -> int:
    """Resolve unlinked files by their full path after a scan."""
    async with session_scope() as s:
        rows = (await s.execute(
            select(TrackFile.id, TrackFile.path, Track.id, Track.title, Track.album, Track.artist)
            .join(Track, Track.id == TrackFile.track_id)
            .where(TrackFile.nd_song_id.is_(None)).limit(500)
        )).all()

    n = 0
    for file_id, path, track_id, title, album, artist in rows:
        # Navidrome may miss a decomposed title (e.g. «и» + U+0306), so normalize each query to NFC.
        for q in dict.fromkeys(_nfc(x) for x in (title, album, artist) if x and x.strip()):
            try:
                res = await nd.search3(q, song_count=100)
            except EXTERNAL_ERRORS as e:
                log.warning("search3 failed for track %s: %r", track_id, e)
                continue
            hit = next((song for song in res.get("song", []) if song.get("id") and _same_path(song.get("path"), path)), None)
            if hit:
                n += await _link_navidrome_file(nd, file_id, path, hit["id"], hit["path"])
                break
    return n


async def _link_navidrome_file(nd, file_id: int, path: str, song_id: str, reported_path: str) -> bool:
    async with session_scope() as s:
        known_owner = (await s.execute(
            select(TrackFile.id, TrackFile.path).where(TrackFile.nd_song_id == song_id)
        )).one_or_none()
    if known_owner is not None:
        if known_owner.id == file_id or _same_path(reported_path, known_owner.path):
            return False
        # search3 may have returned an obsolete path. Verify the song directly before transferring its binding.
        try:
            reported_path = (await nd.get_song(song_id)).get("path")
        except EXTERNAL_ERRORS as e:
            log.warning("getSong failed for %s: %r", song_id, e)
            return False
        if not _same_path(reported_path, path):
            return False

    async with session_scope() as s:
        await lock_library(s)
        file = await s.get(TrackFile, file_id)
        if file is None or file.nd_song_id is not None or file.path != path or not _same_path(reported_path, file.path):
            return False
        owner = await s.scalar(select(TrackFile).where(TrackFile.nd_song_id == song_id))
        if owner is not None:
            if known_owner != (owner.id, owner.path):
                return False
            owner.nd_song_id = None
            await s.flush()
        file.nd_song_id = song_id
        return True


def _nfc(text: str | None) -> str:
    return unicodedata.normalize("NFC", text or "")


async def imports_done(s: AsyncSession, items: list[DownloadItem]) -> None:
    if any((i.query_json or {}).get("import") for i in items):
        await downloads_done(s, items)


async def known_track(s: AsyncSession, q: TrackQuery, meta: dict[str, Any], user_id: int) -> Track | None:
    """The track a download is of, known before there is any file: the library's own if it has the song, else the
    catalog track it was asked for by — a track of the Hub from now on (ARCHITECTURE.md), so it has its place in a
    playlist at once and the file, when it comes, is that track's. None: a provider's file asked for under no
    catalog name — it is a track once imported."""

    have = await find_owned(s, artist=q.artist, title=q.title, duration_s=q.duration_s, isrc=q.isrc,
                               catalog_ref=meta.get("track_ref"))
    if have is not None:
        return have
    ref = str(meta.get("track_ref") or "")
    src, _, ident = ref.partition(":")
    if src not in CATALOGS or not ident:
        return None
    album = meta.get("deezer_album_id")
    names, refs = meta.get("artists") or [], meta.get("artist_refs") or []
    refs = refs if len(refs) == len(names) else []
    return await catalog_tracks.of_catalog(s, CatalogTrack(
        ref=ref, source=src, id=ident, title=q.title, artist=q.artist, artists=names, artist_refs=refs,
        artist_ref=refs[0] if refs else None,
        album_title=meta.get("album") or q.album, album_artist=meta.get("album_artist"), track_no=meta.get("track_no"),
        disc_no=meta.get("disc_no"), isrc=q.isrc or meta.get("isrc"), explicit=q.explicit,
        release_date=meta.get("release_date"), duration_s=q.duration_s or meta.get("duration_s"),
        album_ref=meta.get("album_ref") or (f"dz:{album}" if album else None), cover_url=meta.get("cover_url"),
        cover_small_url=meta.get("cover_url")), user_id=user_id)


async def create_items(
    s: AsyncSession,
    batch: DownloadBatch,
    entries: list[tuple[TrackQuery, dict[str, Any], Candidate | None]],
    *,
    force: bool = False,
    also_playlists: list[str] | None = None,
) -> int:
    """`also_playlists`: playlists besides the batch's own that get the tracks as well. A track known already
    (`known_track`) goes into the playlists now, in the order asked for; a file that is no track yet, when it is
    imported."""
    playlist_ids = list(dict.fromkeys(x for x in (batch.target_playlist_id, *(also_playlists or [])) if x))
    known: list[int] = []
    for q, meta, cand in entries:
        query_json: dict[str, Any] = {"query": q.model_dump(), "meta": meta}
        if cand is not None:
            query_json["selected_file"] = True
        track = await known_track(s, q, meta, batch.user_id)
        if track is not None:
            known.append(track.id)
        elif playlist_ids:
            query_json["playlists"] = playlist_ids
        item = DownloadItem(
            batch_id=batch.id,
            user_id=batch.user_id,
            query_json=query_json,
            chosen_candidate_json=cand.model_dump(mode="json") if cand else None,
            force=force,
        )
        s.add(item)
        await s.flush()
        await enqueue(s, "download_item", {"item_id": item.id})
    if playlist_ids and known:
        await into_playlists(s, batch.user_id, playlist_ids, known)
    return len(entries)


@handler("expand_batch")
async def handle_expand_batch(job: Job) -> None:
    p = job.payload_json
    album_refs: list[str] = list(p.get("album_refs") or [])
    if p.get("artist_ref"):
        types = set(p.get("record_types") or ["album", "single", "ep"])
        async with session_scope() as s:
            _, _, _, pages = await artist_page.whole_artist(s, p["artist_ref"], include_sources=False)
        # oldest first, so singles that are later included in an album don't win the album slot
        album_refs += [a.ref for a in sorted((a for page in pages for a in page.albums),
                                            key=lambda a: a.release_date or date.min)
                       if a.record_type in types]
    entries: list[tuple[TrackQuery, dict[str, Any], Candidate | None]] = []
    seen: set[tuple[str, str | None]] = set()
    for ref in album_refs:
        try:
            album = await get_catalog_album(ref)
        except (CatalogNotFound, PermanentError) as e:  # one dead ref must not sink the whole batch
            log.warning("expand_batch %s: skip album %s: %r", p["batch_id"], ref, e)
            continue
        for t in album.tracks or []:
            key = (t.isrc or f"{t.artist}|{t.title}".casefold(), edition_version(t))
            if key in seen:
                continue
            seen.add(key)
            entries.append((query_from_track(t), meta_from_catalog(t, album), None))
    for ref in p.get("track_refs") or []:
        try:
            t = await svc.track(ref)
        except CatalogNotFound as e:
            log.warning("expand_batch %s: skip track %s: %r", p["batch_id"], ref, e)
            continue

        if saved := await remembered_track(ref):
            t = combined_track([t, saved])
        entries.append((query_from_track(t), meta_from_catalog(t), None))
    async with session_scope() as s:
        batch = await s.get(DownloadBatch, int(p["batch_id"]))
        if batch is None:
            return
        await create_items(s, batch, entries, force=bool(p.get("force")), also_playlists=p.get("also_playlists"))
    notify()
    bus.publish(batch.user_id, "batch", {"batch_id": batch.id, "queued": len(entries)})
