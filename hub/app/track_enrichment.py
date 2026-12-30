"""DB-only batch track enrichment lookup and gentle listener-aware background warmer."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections import deque
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import and_, case, exists, func, not_, or_, select, tuple_
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app import activity, background_policy, links, music_videos, relay, song_facts
from app.catalog.models import split_ref
from app.db import session_scope
from app.errors import EXTERNAL_ERRORS, ServiceError, explain
from app.events import bus
from app.models.base import naive, utcnow
from app.models.catalog import CatalogCache
from app.models.enrichment import MusicVideoCache, SongFactsCache
from app.models.library import Track, TrackCatalogRef, TrackFile, TrackLink
from app.models.playlists import Playlist, PlaylistItem
from app.models.plays import PlayEvent
from app.services import svc

log = logging.getLogger(__name__)

SPOTIFY_RECHECK_TTL = links.SPOTIFY_NEGATIVE_WORKER_TTL
STARTUP_GRACE_S = 35.0
NOOP_GAP_S = 0.25
HOT_IDLE_GAP_S = 6.0
IDLE_GAP_S = 12.0
LISTENING_GAP_S = 45.0
BACKOFF_MIN_S = 120.0
BACKOFF_MAX_S = 1800.0
CANDIDATES_LIMIT = 60
MAX_HOT = 1000
MAX_WARM_BATCH = 200
MAX_ATTEMPTED_IN_PASS = 50_000

_UPLOAD_PREFIXES = ("upload:", "up:")
_SERVICE_BY_PREFIX: dict[str, str] = {
    "sp": "spotify",
    "ym": "yandex",
    "dz": "deezer",
    "yt": "youtube",
    "ytm": "ytm",
    "sc": "soundcloud",
}

_hot: deque[int] = deque()
_asked = asyncio.Event()


@dataclass(frozen=True, slots=True)
class EnrichmentQueryItem:
    key: str
    track_id: int | None = None
    nd_song_id: str | None = None
    ref: str | None = None
    artist: str = ""
    title: str = ""


@dataclass(frozen=True, slots=True)
class EnrichmentItemResult:
    track_id: int | None = None
    facts: song_facts.SongFactsResult | None = None
    video: music_videos.MusicVideoInfo | None = None
    spotify_plays: int | None = None
    spotify_id: str | None = None
    spotify_checked: bool = False
    pending: bool = False


def _str_or_none(value: object) -> str | None:
    if isinstance(value, str):
        stripped = value.strip()
        return stripped or None
    return None


def _int_or_none(value: object) -> int | None:
    if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
        return value
    return None


def _spotify_recently_checked(catalog: dict[str, object] | None, now: datetime) -> bool:
    if not catalog:
        return False
    raw = _str_or_none(catalog.get("spotify_checked_at"))
    if not raw:
        return False
    try:
        checked_at = naive(datetime.fromisoformat(raw))
    except ValueError:
        return False
    return checked_at is not None and (now - checked_at) < SPOTIFY_RECHECK_TTL


def _facts_fresh(row: SongFactsCache, now: datetime) -> bool:
    ttl = song_facts.FOUND_TTL if row.status == "found" else song_facts.EMPTY_TTL
    return (now - row.fetched_at) < ttl


def _video_fresh(row: MusicVideoCache, now: datetime) -> bool:
    ttl = music_videos.FOUND_TTL if row.status == "found" else music_videos.NONE_TTL
    return (now - row.fetched_at) < ttl


def _is_upload_ref(ref: str | None) -> bool:
    return bool(ref and ref.startswith(_UPLOAD_PREFIXES))


def _is_upload(track: Track | None, ref: str | None) -> bool:
    if _is_upload_ref(ref):
        return True
    if track is not None:
        return bool(track.personal_only or _is_upload_ref(track.ref))
    return False


def _has_lookup_target(item: EnrichmentQueryItem) -> bool:
    return bool(item.track_id or item.nd_song_id or item.ref or item.artist.strip() or item.title.strip())


def _dedupe_items(items: list[EnrichmentQueryItem]) -> list[EnrichmentQueryItem]:
    deduped: dict[str, EnrichmentQueryItem] = {}
    for item in items:
        existing = deduped.get(item.key)
        if existing is None or (not _has_lookup_target(existing) and _has_lookup_target(item)):
            deduped[item.key] = item
    return list(deduped.values())


def _enqueue(track_ids: list[int]) -> None:
    for tid in track_ids:
        if tid > 0 and tid not in _hot:
            _hot.append(tid)
    while len(_hot) > MAX_HOT:
        _hot.popleft()
    if track_ids:
        _asked.set()


def ask_warm_enrichment(track_ids: list[int]) -> None:
    """Enqueue library tracks for gentle background enrichment in the worker process."""
    unique = list(dict.fromkeys(tid for tid in track_ids if tid > 0))[:MAX_WARM_BATCH]
    if not unique:
        return
    if relay.role() == "api":
        relay.send("warm_enrichment", track_ids=unique)
        return
    _enqueue(unique)


@relay.on("warm_enrichment")
def _relayed(msg: dict[str, object]) -> None:
    if relay.role() != "worker":
        return
    raw = msg.get("track_ids")
    if not isinstance(raw, list):
        return
    ids = [int(v) for v in raw if isinstance(v, int) and not isinstance(v, bool) and v > 0]
    _enqueue(ids)


async def _resolve_tracks_bulk(
    s: AsyncSession,
    items: list[EnrichmentQueryItem],
    *,
    viewer_id: int | None,
) -> tuple[dict[str, Track], dict[int, str]]:
    """Resolve `item.key -> visible Track` and `track_id -> spotify_id` in bulk queries."""
    direct_tids: set[int] = set()
    nd_ids: set[str] = set()
    catalog_refs: set[str] = set()
    provider_pairs: set[tuple[str, str]] = set()

    for item in items:
        if item.track_id is not None and item.track_id > 0:
            direct_tids.add(item.track_id)
        if item.nd_song_id:
            nd_ids.add(item.nd_song_id)
        if item.ref and not _is_upload_ref(item.ref):
            src, ident = split_ref(item.ref)
            if src == "lib" and ident.isdigit():
                direct_tids.add(int(ident))
            elif ident:
                catalog_refs.add(item.ref)
                service = _SERVICE_BY_PREFIX.get(src)
                if service is not None:
                    provider_pairs.add((service, ident))

    nd_to_tid: dict[str, int] = {}
    if nd_ids:
        rows = (
            await s.execute(
                select(TrackFile.nd_song_id, TrackFile.track_id).where(
                    TrackFile.main.is_(True),
                    TrackFile.nd_song_id.in_(nd_ids),
                )
            )
        ).all()
        nd_to_tid = {str(nd): int(tid) for nd, tid in rows if nd is not None}

    ref_to_tid: dict[str, int] = {}
    if catalog_refs:
        rows = (await s.execute(select(Track.ref, Track.id).where(Track.ref.in_(catalog_refs)))).all()
        ref_to_tid = {str(ref): int(tid) for ref, tid in rows if ref is not None}
        missing_refs = catalog_refs - ref_to_tid.keys()
        if missing_refs:
            alt_rows = (
                await s.execute(
                    select(TrackCatalogRef.ref, TrackCatalogRef.track_id).where(TrackCatalogRef.ref.in_(missing_refs))
                )
            ).all()
            for ref, tid in alt_rows:
                ref_to_tid.setdefault(str(ref), int(tid))

    pair_to_tid: dict[tuple[str, str], int] = {}
    if provider_pairs:
        link_rows = (
            await s.execute(
                select(TrackLink.service, TrackLink.external_id, TrackLink.track_id).where(
                    tuple_(TrackLink.service, TrackLink.external_id).in_(provider_pairs)
                )
            )
        ).all()
        for service, ext_id, tid in link_rows:
            pair_to_tid.setdefault((str(service), str(ext_id)), int(tid))

    item_tid: dict[str, int] = {}
    all_tids: set[int] = set(direct_tids)
    for item in items:
        tid: int | None = item.track_id if (item.track_id is not None and item.track_id > 0) else None
        if tid is None and item.nd_song_id:
            tid = nd_to_tid.get(item.nd_song_id)
        if tid is None and item.ref and not _is_upload_ref(item.ref):
            src, ident = split_ref(item.ref)
            if src == "lib" and ident.isdigit():
                tid = int(ident)
            else:
                tid = ref_to_tid.get(item.ref)
                if tid is None and (service := _SERVICE_BY_PREFIX.get(src)):
                    tid = pair_to_tid.get((service, ident))
        if tid is not None:
            item_tid[item.key] = tid
            all_tids.add(tid)

    tracks_by_id: dict[int, Track] = {}
    sp_link_by_tid: dict[int, str] = {}
    if all_tids:
        loaded = (await s.scalars(select(Track).where(Track.id.in_(all_tids)))).all()
        for track in loaded:
            # Never leak another listener's sandboxed personal upload track ID or metadata.
            if track.personal_only and (viewer_id is None or track.created_by != viewer_id):
                continue
            tracks_by_id[int(track.id)] = track
        if tracks_by_id:
            sp_rows = (
                await s.execute(
                    select(TrackLink.track_id, TrackLink.external_id).where(
                        TrackLink.track_id.in_(tracks_by_id.keys()),
                        TrackLink.service == "spotify",
                    )
                )
            ).all()
            sp_link_by_tid = {int(tid): str(ext_id) for tid, ext_id in sp_rows if ext_id}

    resolved: dict[str, Track] = {}
    for key, tid in item_tid.items():
        if (track := tracks_by_id.get(tid)) is not None:
            resolved[key] = track
    return resolved, sp_link_by_tid


async def _load_caches_bulk(
    s: AsyncSession,
    *,
    facts_keys: set[str],
    clip_keys: set[str],
    track_ids: set[int],
    sp_ids: set[str],
    now: datetime,
) -> tuple[
    dict[str, SongFactsCache],
    dict[int, SongFactsCache],
    dict[str, MusicVideoCache],
    dict[int, MusicVideoCache],
    dict[str, int],
]:
    """Load fresh facts, video, and Spotify track cache rows in up to three bulk queries."""
    facts_by_key: dict[str, SongFactsCache] = {}
    facts_by_tid: dict[int, SongFactsCache] = {}
    if facts_keys or track_ids:
        clauses = []
        if facts_keys:
            clauses.append(SongFactsCache.lookup_key.in_(facts_keys))
        if track_ids:
            clauses.append(SongFactsCache.track_id.in_(track_ids))
        for row in (await s.scalars(select(SongFactsCache).where(or_(*clauses)))).all():
            if not _facts_fresh(row, now):
                continue
            facts_by_key[row.lookup_key] = row
            if row.track_id is not None:
                prev = facts_by_tid.get(row.track_id)
                if prev is None or row.fetched_at > prev.fetched_at:
                    facts_by_tid[row.track_id] = row

    video_by_key: dict[str, MusicVideoCache] = {}
    video_by_tid: dict[int, MusicVideoCache] = {}
    if clip_keys or track_ids:
        clauses = []
        if clip_keys:
            clauses.append(MusicVideoCache.lookup_key.in_(clip_keys))
        if track_ids:
            clauses.append(MusicVideoCache.track_id.in_(track_ids))
        for row in (await s.scalars(select(MusicVideoCache).where(or_(*clauses)))).all():
            if not _video_fresh(row, now):
                continue
            video_by_key[row.lookup_key] = row
            if row.track_id is not None:
                prev = video_by_tid.get(row.track_id)
                if prev is None or row.fetched_at > prev.fetched_at:
                    video_by_tid[row.track_id] = row

    sp_plays_by_id: dict[str, int] = {}
    if sp_ids:
        cache_keys = [f"sp:track:{sp_id}" for sp_id in sp_ids]
        for row in (await s.scalars(select(CatalogCache).where(CatalogCache.key.in_(cache_keys)))).all():
            if row.fetched_at + timedelta(seconds=row.ttl_s) < now:
                continue
            val = (row.payload_json or {}).get("v")
            if isinstance(val, dict) and (plays := _int_or_none(val.get("spotify_plays"))) is not None:
                sp_plays_by_id[row.key.removeprefix("sp:track:")] = plays

    return facts_by_key, facts_by_tid, video_by_key, video_by_tid, sp_plays_by_id


async def read_enrichment_batch(
    s: AsyncSession,
    items: list[EnrichmentQueryItem],
    *,
    warm: bool = True,
    viewer_id: int | None = None,
) -> dict[str, EnrichmentItemResult]:
    """Read cached facts, video, and Spotify plays strictly from PostgreSQL (zero external HTTP calls)."""
    if not items:
        return {}
    unique_items = _dedupe_items(items)
    now = utcnow()
    sp_enabled = svc.spotify is not None
    resolved, sp_link_by_tid = await _resolve_tracks_bulk(s, unique_items, viewer_id=viewer_id)

    prepared: list[tuple[EnrichmentQueryItem, Track | None, str, str, str, str, str | None, int | None, bool]] = []
    facts_keys: set[str] = set()
    clip_keys: set[str] = set()
    active_tids: set[int] = set()
    lookup_sp_ids: set[str] = set()

    for item in unique_items:
        track = resolved.get(item.key)
        if _is_upload(track, item.ref):
            prepared.append((item, track, "", "", "", "", None, None, True))
            continue
        eff_artist = (track.artist if track and track.artist else item.artist).strip()
        eff_title = (track.title if track and track.title else item.title).strip()
        primary_artist = eff_artist.split(",")[0].strip() or eff_artist
        f_key = song_facts.make_lookup_key(primary_artist, eff_title) if primary_artist and eff_title else ""
        c_key = music_videos._make_lookup_key(primary_artist, eff_title) if primary_artist and eff_title else ""
        if f_key:
            facts_keys.add(f_key)
        if c_key:
            clip_keys.add(c_key)
        if track is not None:
            active_tids.add(track.id)
        cat = dict(track.catalog or {}) if track is not None else {}
        sp_id = _str_or_none(cat.get("spotify_id")) or (sp_link_by_tid.get(track.id) if track is not None else None)
        if not sp_id and item.ref and item.ref.startswith("sp:"):
            sp_id = _str_or_none(item.ref[3:])
        if not sp_id and track is not None and track.ref and track.ref.startswith("sp:"):
            sp_id = _str_or_none(track.ref[3:])
        sp_plays = _int_or_none(cat.get("spotify_plays"))
        if sp_plays is None and sp_id:
            lookup_sp_ids.add(sp_id)
        prepared.append((item, track, primary_artist, eff_title, f_key, c_key, sp_id, sp_plays, False))

    facts_by_key, facts_by_tid, video_by_key, video_by_tid, sp_cache = await _load_caches_bulk(
        s, facts_keys=facts_keys, clip_keys=clip_keys, track_ids=active_tids, sp_ids=lookup_sp_ids, now=now,
    )

    out: dict[str, EnrichmentItemResult] = {}
    warm_ids: list[int] = []
    for item, track, primary_artist, eff_title, f_key, c_key, sp_id, sp_plays, is_upload in prepared:
        tid = track.id if track is not None else None
        if is_upload or not primary_artist or not eff_title:
            out[item.key] = EnrichmentItemResult(
                track_id=tid,
                facts=song_facts.SongFactsResult(found=False),
                video=music_videos.MusicVideoInfo(found=False),
                spotify_checked=True,
                pending=False,
            )
            continue

        f_row = facts_by_key.get(f_key) or (facts_by_tid.get(tid) if tid is not None else None)
        facts_res = (
            song_facts._result_from_row(f_row, fallback_artist=primary_artist, fallback_title=eff_title)
            if f_row is not None
            else None
        )

        v_row = video_by_key.get(c_key) or (video_by_tid.get(tid) if tid is not None else None)
        video_res = music_videos._info_from_row(v_row) if v_row is not None else None

        eff_plays = sp_plays if sp_plays is not None else (sp_cache.get(sp_id) if sp_id else None)
        cat = dict(track.catalog or {}) if track is not None else {}
        recently_checked_sp = track is not None and _spotify_recently_checked(cat, now)
        needs_sp = sp_enabled and track is not None and eff_plays is None and not recently_checked_sp
        spotify_checked = (eff_plays is not None) or recently_checked_sp or (not sp_enabled) or is_upload
        pending = (facts_res is None) or (video_res is None) or needs_sp
        if pending and warm and tid is not None:
            warm_ids.append(tid)

        out[item.key] = EnrichmentItemResult(
            track_id=tid,
            facts=facts_res,
            video=video_res,
            spotify_plays=eff_plays,
            spotify_id=sp_id,
            spotify_checked=spotify_checked,
            pending=pending,
        )

    if warm and warm_ids:
        ask_warm_enrichment(warm_ids)
    return out


async def _has_fresh_facts(s: AsyncSession, *, lookup_key: str, track_id: int, now: datetime) -> bool:
    if lookup_key and (row := await s.get(SongFactsCache, lookup_key)) is not None and _facts_fresh(row, now):
        if row.track_id is None:
            row.track_id = track_id
            await s.commit()
        return True
    rows = (await s.scalars(select(SongFactsCache).where(SongFactsCache.track_id == track_id))).all()
    return any(_facts_fresh(row, now) for row in rows)


async def _has_fresh_video(s: AsyncSession, *, lookup_key: str, track_id: int, now: datetime) -> bool:
    if lookup_key and (row := await s.get(MusicVideoCache, lookup_key)) is not None and _video_fresh(row, now):
        if row.track_id is None:
            row.track_id = track_id
            await s.commit()
        return True
    rows = (await s.scalars(select(MusicVideoCache).where(MusicVideoCache.track_id == track_id))).all()
    return any(_video_fresh(row, now) for row in rows)


async def warm_single_track(
    track_id: int,
    *,
    errors: list[ServiceError] | None = None,
) -> tuple[bool, bool]:
    """Warm missing facts, music video (+ thumbnail), and Spotify stats for one track.

    Returns `(updated, did_external)` where `did_external` indicates whether at least one
    outbound lookup was attempted (so the warmer sleeps instead of spinning on silent failures).
    """
    now = utcnow()
    async with session_scope() as s:
        track = await s.get(Track, track_id)
        if track is None or _is_upload(track, track.ref):
            return False, False
        eff_artist = (track.artist or "").strip()
        eff_title = (track.title or "").strip()
        if not eff_artist or not eff_title:
            return False, False
        primary_artist = eff_artist.split(",")[0].strip() or eff_artist
        f_key = song_facts.make_lookup_key(primary_artist, eff_title)
        c_key = music_videos._make_lookup_key(primary_artist, eff_title)
        cat = dict(track.catalog or {})
        need_facts = not await _has_fresh_facts(s, lookup_key=f_key, track_id=track_id, now=now)
        need_video = not await _has_fresh_video(s, lookup_key=c_key, track_id=track_id, now=now)
        need_spotify = (
            svc.spotify is not None
            and _int_or_none(cat.get("spotify_plays")) is None
            and not _spotify_recently_checked(cat, now)
        )

    if not (need_facts or need_video or need_spotify):
        return False, False

    updated = False
    did_external = False
    if need_facts:
        did_external = True
        try:
            async with session_scope() as s:
                await song_facts.get_song_facts(s, track_id=track_id)
                updated = await _has_fresh_facts(s, lookup_key=f_key, track_id=track_id, now=utcnow()) or updated
        except (*EXTERNAL_ERRORS, SQLAlchemyError, ValueError) as exc:
            err = explain(exc, "lyrics")
            if err.retryable and errors is not None:
                errors.append(err)
            log.info("enrichment warmer: song facts %s failed: %r", track_id, exc)

    if need_video:
        did_external = True
        try:
            mv = await music_videos.discover_music_video(track_id=track_id)
            updated = True
            if mv.found and mv.youtube_id:
                try:
                    await music_videos.fetch_thumbnail(mv.youtube_id)
                except (*EXTERNAL_ERRORS, music_videos.ValidationError) as exc:
                    log.debug("enrichment warmer: thumb %s skipped: %r", mv.youtube_id, exc)
        except (*EXTERNAL_ERRORS, SQLAlchemyError, ValueError) as exc:
            err = explain(exc, "youtube")
            if err.retryable and errors is not None:
                errors.append(err)
            log.info("enrichment warmer: music video %s failed: %r", track_id, exc)

    if need_spotify:
        did_external = True
        try:
            _, _, sp_updated = await links.fetch_and_cache_spotify_track_stats(
                track_id=track_id,
                negative_ttl=SPOTIFY_RECHECK_TTL,
                errors=errors,
            )
            updated = updated or sp_updated
        except (SQLAlchemyError, ValueError) as exc:
            log.info("enrichment warmer: spotify stats %s failed: %r", track_id, exc)

    if updated:
        bus.broadcast("enrichment", {"track_id": track_id})
    return updated, did_external


async def _candidates(*, exclude_ids: set[int] | None = None) -> list[int]:
    """Select library tracks missing enrichment ordered by likes, playlists, recent plays, then newest."""
    now = utcnow()
    sf_found = now - song_facts.FOUND_TTL
    sf_empty = now - song_facts.EMPTY_TTL
    mv_found = now - music_videos.FOUND_TTL
    mv_none = now - music_videos.NONE_TTL
    sp_cutoff = (now - SPOTIFY_RECHECK_TTL).isoformat()

    liked_sq = (
        select(PlaylistItem.track_id)
        .join(Playlist, Playlist.id == PlaylistItem.playlist_id)
        .where(Playlist.kind == "liked")
        .distinct()
        .subquery()
    )
    pl_sq = (
        select(PlaylistItem.track_id)
        .join(Playlist, Playlist.id == PlaylistItem.playlist_id)
        .where(Playlist.kind == "user")
        .distinct()
        .subquery()
    )
    pe_sq = (
        select(PlayEvent.track_id, func.max(PlayEvent.ts).label("last_ts"))
        .where(PlayEvent.track_id.is_not(None))
        .group_by(PlayEvent.track_id)
        .subquery()
    )

    has_fresh_facts = exists(
        select(1).where(
            SongFactsCache.track_id == Track.id,
            or_(
                and_(SongFactsCache.status == "found", SongFactsCache.fetched_at > sf_found),
                and_(SongFactsCache.status != "found", SongFactsCache.fetched_at > sf_empty),
            ),
        )
    )
    has_fresh_video = exists(
        select(1).where(
            MusicVideoCache.track_id == Track.id,
            or_(
                and_(MusicVideoCache.status == "found", MusicVideoCache.fetched_at > mv_found),
                and_(MusicVideoCache.status != "found", MusicVideoCache.fetched_at > mv_none),
            ),
        )
    )
    sp_plays_col = func.jsonb_extract_path_text(Track.catalog, "spotify_plays")
    sp_checked_col = func.jsonb_extract_path_text(Track.catalog, "spotify_checked_at")
    missing_sp = and_(sp_plays_col.is_(None), or_(sp_checked_col.is_(None), sp_checked_col < sp_cutoff))
    missing_any = (
        or_(not_(has_fresh_facts), not_(has_fresh_video), missing_sp)
        if svc.spotify is not None
        else or_(not_(has_fresh_facts), not_(has_fresh_video))
    )

    conds = [
        Track.personal_only.is_(False),
        or_(Track.ref.is_(None), and_(not_(Track.ref.like("upload:%")), not_(Track.ref.like("up:%")))),
        func.btrim(Track.artist) != "",
        func.btrim(Track.title) != "",
        missing_any,
    ]
    if exclude_ids:
        conds.append(Track.id.not_in(exclude_ids))

    priority = case(
        (liked_sq.c.track_id.is_not(None), 0),
        (pl_sq.c.track_id.is_not(None), 1),
        (pe_sq.c.track_id.is_not(None), 2),
        else_=3,
    )
    stmt = (
        select(Track.id)
        .outerjoin(liked_sq, liked_sq.c.track_id == Track.id)
        .outerjoin(pl_sq, pl_sq.c.track_id == Track.id)
        .outerjoin(pe_sq, pe_sq.c.track_id == Track.id)
        .where(*conds)
        .order_by(priority, pe_sq.c.last_ts.desc().nulls_last(), Track.id.desc())
        .limit(CANDIDATES_LIMIT)
    )
    async with session_scope() as s:
        return [int(tid) for tid in (await s.scalars(stmt)).all()]


async def _idle(seconds: float, *, wake_on_hot: bool = True) -> None:
    if wake_on_hot and _hot:
        await asyncio.sleep(0)
        return
    wait_s = max(0.05, seconds)
    _asked.clear()
    with contextlib.suppress(TimeoutError):
        await asyncio.wait_for(_asked.wait(), wait_s)


async def enrichment_warmer_loop() -> None:
    """Gentle listener-aware loop warming Genius facts, music videos, thumbnails, and Spotify plays."""
    backlog: deque[int] = deque()
    attempted_in_pass: set[int] = set()
    read_at = 0.0
    backoff = 0.0
    background_policy.register_wake(_asked.set)
    await asyncio.sleep(STARTUP_GRACE_S)
    while True:
        is_hot = bool(_hot)
        if is_hot:
            tid = _hot.popleft()
        else:
            pol = await background_policy.current()
            if not background_policy.is_active_now(pol):
                await _idle(min(300.0, background_policy.seconds_until_window(pol)))
                continue
            if not backlog:
                if len(attempted_in_pass) > MAX_ATTEMPTED_IN_PASS:
                    attempted_in_pass.clear()
                if not attempted_in_pass and time.monotonic() - read_at < 60:
                    await _idle(60.0)
                    continue
                try:
                    found = await _candidates(exclude_ids=attempted_in_pass)
                    if not found and attempted_in_pass:
                        attempted_in_pass.clear()
                        if time.monotonic() - read_at < 60:
                            await _idle(60.0)
                            continue
                        found = await _candidates()
                    backlog = deque(found)
                except (SQLAlchemyError, OSError) as exc:
                    log.warning("enrichment warmer: failed to load candidates: %r", exc)
                read_at = time.monotonic()
                if not backlog:
                    await _idle(60.0)
                    continue
            tid = backlog.popleft()
            attempted_in_pass.add(tid)

        rate_errors: list[ServiceError] = []
        did_external = False
        try:
            _, did_external = await warm_single_track(tid, errors=rate_errors)
        except (SQLAlchemyError, *EXTERNAL_ERRORS, ValueError) as exc:
            did_external = True
            err = explain(exc)
            if err.retryable:
                rate_errors.append(err)
            log.info("enrichment warmer: track %s failed: %r", tid, exc)

        if rate_errors:
            backoff = min(BACKOFF_MAX_S, max(BACKOFF_MIN_S, backoff * 2))
            log.info("enrichment warmer: upstream %s, backing off for %.0f s", rate_errors[0].kind, backoff)
            await asyncio.sleep(backoff)
            continue

        backoff = 0.0
        if did_external:
            gap = LISTENING_GAP_S if activity.listening() else (HOT_IDLE_GAP_S if is_hot else IDLE_GAP_S)
            await asyncio.sleep(gap)
        else:
            await asyncio.sleep(NOOP_GAP_S)
