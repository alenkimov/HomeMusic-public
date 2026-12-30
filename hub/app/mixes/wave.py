"""«Моя волна»: an endless stream for the user's taste, handed out 5 tracks at a time and picked again
after every action.

- A session (`WaveSession`) keeps a pool of candidates made by the generators of «Микс дня» (`app.mixes.build`:
  the same sources, filters and score), the tracks handed out and not started yet, the last 50 played, and the
  session's own skips and likes. Started from a track or an artist («Волна по треку») the pool comes from that
  seed's radios and the seed plays first; without one — from the taste profile, as a mix. A wave by a Navidrome
  artist (the app's «Радиостанции») adds the artist's library songs to its Deezer radios; its artist plays once in 3.
- Every `next` brings the events since the previous one and picks again: an early skip (< 30 s) or «Не нравится»
  lowers the artist and what sounds like the track (the embedder's vectors); a ♥ or a track played to its end adds
  its YouTube Music radio to the pool (`session_radio`) and raises what sounds like it. An artist plays at most once
  in 8 tracks; the mode keeps the familiar share of a mix.
- The tracks the client still has ahead (`queued`) are picked again with the rest. Offers removed from the queue
  are excluded from new picks.
- Sources answer at their own pace: a request waits for them `wave_wait_s`, what comes later joins the pool in the
  background (one lock per session). A pool running low is refilled from the radios of the next seeds.
- Tracks play as a stream from the Hub (their files are prefetched); one played to its end is downloaded quietly,
  as an economy import downloads a track once listened to (a ♥ downloads it anyway: the clients' ♥).
- For the admin's analytics a session keeps where and by what client it was started, and every
  track handed out goes to `wave_items`; a session not asked for `KEEP` has its heavy state cleared to a summary,
  the row stays. The wave itself never reads any of it.
"""

from __future__ import annotations

import asyncio
import logging
import math
import random
import time
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app import auth, listen, playlists
from app.catalog import artist_page, lookup, track_records
from app.catalog.models import STREAMING_CATALOGS, CatalogNotFound, CatalogTrack, numeric_id, split_ref
from app.catalog.registry import library_track as registered_track
from app.config import get_settings
from app.db import session_scope
from app.errors import EXTERNAL_ERRORS
from app.library.tracks import by_ref
from app.listen import ahead
from app.matching.normalize import fingerprint
from app.mixes import (
    build,
    candidates,
    context_seed,
    embedder,
    smart_order,
    sources,
    taste_select,
    wave_pool,
    wave_sources,
)
from app.mixes.core import settings_of
from app.mixes.resolve import library_track
from app.mixes.taste import TasteTrack, artist_key
from app.mixes.taste_build import build_cached_profile, cache_prepared_profile
from app.mixes.taste_math import V2Profile
from app.mixes.taste_select import prepare
from app.mixes.taste_select import seeds as select_seeds
from app.mixes.wave_events import learn, record
from app.mixes.wave_picking import _disliked, _session_weights, _vectors, attach_signals, pick, warm_initial_vectors
from app.mixes.wave_pool import _refill, weights
from app.mixes.wave_state import (
    ARTIST_ALBUMS_MAX,
    ARTIST_SONGS_MAX,
    BATCH,
    CLEARED_KEYS,
    HISTORY_MAX,
    KEEP,
    POOL_LOW,
    TITLES,
    Runtime,
    State,
    WaveError,
    _profile,
    _recording_keys,
    _rt,
    _runtime,
    _save,
    fp_of,
    prune_inactive,
)
from app.models.accounts import User
from app.models.artists import TrackArtist
from app.models.base import utcnow
from app.models.library import Track, TrackFile
from app.models.mixes import WaveItem, WaveSession
from app.models.plays import PlayEvent
from app.services import svc

log = logging.getLogger(__name__)
START_GATHER_MAX_S = 6.0
START_BUDGET_S = 8.5
CLEAR_OLD_EVERY_S = 3600.0
_last_clear_at = 0.0
_clear_task: asyncio.Task[None] | None = None


def _schedule_clear_old() -> None:
    """Run old-session cleanup in the background at most once an hour instead of blocking every wave start."""
    global _last_clear_at, _clear_task
    now_m = time.monotonic()
    if _last_clear_at and now_m - _last_clear_at < CLEAR_OLD_EVERY_S:
        return
    if _clear_task is not None and not _clear_task.done():
        return
    _last_clear_at = now_m

    async def _run() -> None:
        try:
            async with session_scope() as s:
                await clear_old(s)
        except (SQLAlchemyError, OSError, RuntimeError):
            log.exception("wave: background clear_old failed")

    _clear_task = asyncio.create_task(_run())


def title_of(seed: dict[str, Any] | None) -> str:
    if not seed:
        return "Моя волна"
    if seed.get("ref"):
        return f"Волна по треку «{seed.get('title')}»"
    if seed.get("artist") or seed.get("artist_ref") or seed.get("nd_artist_id"):
        return f"Волна: {seed.get('artist')}"
    return str(seed.get("title") or "Похожие треки")


@dataclass
class Batch:
    session_id: str
    title: str
    mode: str
    seed: dict[str, Any] | None
    tracks: list[candidates.Cand]
    pending: bool  # sources still answering in the background
    recorded: Any = None
    tag_filter: dict[str, str] | None = None


async def _artist_songs(nd, artist_id: str, name: str) -> list[CatalogTrack]:
    """The Navidrome artist's songs, as catalog-like tracks (their Deezer record when the Hub has one)."""
    artist = await nd.get_artist(artist_id)
    albums = [a["id"] for a in artist.get("album") or [] if a.get("id")][:ARTIST_ALBUMS_MAX]
    found = await asyncio.gather(*(nd.get_album(a) for a in albums), return_exceptions=True)
    key = artist_key(name)
    songs: dict[str, dict[str, Any]] = {}
    for album in found:
        if isinstance(album, BaseException):
            continue
        for x in album.get("song") or []:
            ids = {x.get("artistId"), *(a.get("id") for a in x.get("artists") or [])}
            if x.get("id") and (artist_id in ids or artist_key(x.get("artist")) == key):
                songs.setdefault(x["id"], x)
    picked = random.sample(list(songs), min(ARTIST_SONGS_MAX, len(songs)))
    async with session_scope() as s:
        rows = {
            nd: t
            for nd, t in (await s.execute(
                select(TrackFile.nd_song_id, Track)
                .join(Track, Track.id == TrackFile.track_id)
                .where(TrackFile.main, TrackFile.nd_song_id.in_(picked))
            )).all()
            if nd
        }
    out = []
    for sid in picked:
        if (t := rows.get(sid)) is not None:
            out.append(library_track(t))
        else:
            x = songs[sid]
            out.append(CatalogTrack(ref=f"nd:{sid}", source="nd", id=sid, title=x.get("title") or "",
                                    artist=x.get("artist") or name, artists=[x.get("artist") or name],
                                    album_title=x.get("album"), duration_s=x.get("duration")))
    return out


async def _catalog_artist(name: str, songs: list[CatalogTrack]) -> str | None:
    """Find a catalog artist by a known song or by name."""

    key = artist_key(name)
    for t in songs:
        if (lookup.source_available(t.ref) and (full := await track_records.catalog_track(t.ref)) is not None
                and full.artist_ref and artist_key(full.artist) == key):
            return full.artist_ref
    try:
        return await build.artist_by_name(name)
    except lookup.CatalogUnavailable:
        return None


async def _seed(seed: dict[str, Any], user: User | None = None) -> tuple[CatalogTrack | None, dict[str, Any] | None]:
    """The track or the artist a wave starts from."""
    if seed.get("by_artist"):
        nd_id = seed.get("nd_song_id")
        ref = seed.get("ref") or ""
        if ref.startswith("nd:"):
            nd_id = ref[3:]
        if nd_id and user is not None:
            nd = auth.user_navidrome(user)
            try:
                artist_id = (await nd.get_song(nd_id)).get("artistId")
            except EXTERNAL_ERRORS as e:
                raise WaveError(404, "Исполнитель трека не найден") from e
            finally:
                await nd.aclose()
            if artist_id:
                return await _seed({"nd_artist_id": artist_id}, user)
        elif ref.partition(":")[0] in STREAMING_CATALOGS:
            track = await track_records.catalog_track(ref)
            if track and track.artist_ref:
                return await _seed({"artist_ref": track.artist_ref}, user)
        elif ref.startswith("lib:"):
            async with session_scope() as s:
                ident = await s.scalar(select(TrackArtist.artist_id).where(
                    TrackArtist.track_id == numeric_id(ref[4:]),
                ).order_by(TrackArtist.position).limit(1))
            if ident is not None:
                return await _seed({"artist_ref": f"artist:{ident}"}, user)
        raise WaveError(404, "Исполнитель трека не найден")
    if nd := seed.get("nd_song_id"):
        async with session_scope() as s:
            t = (await s.execute(
                select(Track)
                .join(TrackFile, (TrackFile.track_id == Track.id) & TrackFile.main)
                .where(TrackFile.nd_song_id == nd)
                .limit(1)
            )).scalar_one_or_none()
            lt = library_track(t) if t is not None else None
        if lt is None:
            raise WaveError(404, "Песни нет в библиотеке")
        if lt.source in STREAMING_CATALOGS and (full := await track_records.catalog_track(lt.ref)) is not None:
            lt = full  # the artist's ref for its radio
        return lt, None
    if ref := seed.get("ref"):
        if ref.startswith("nd:"):
            return await _seed({"nd_song_id": ref[3:]}, user)
        if ref.startswith("file:"):
            c = await listen.file_candidate(ref)
            if c is None or not c.artist.strip() or not c.title.strip():
                raise WaveError(404, "Файл не найден: повторите поиск")
            return CatalogTrack(ref=ref, source="file", id=c.provider_id, title=c.title, artist=c.artist,
                                artists=[c.artist], album_title=c.album, duration_s=c.duration_s,
                                explicit=c.explicit, cover_url=c.cover_url, cover_small_url=c.cover_url), None
        if ref.startswith("lib:"):
            async with session_scope() as s:
                if track := await by_ref(s, ref):
                    return registered_track(track), None
        if ref.partition(":")[0] not in STREAMING_CATALOGS or (t := await track_records.catalog_track(ref)) is None:
            raise WaveError(404, "Трек не найден в каталоге")
        return t, None
    if ref := seed.get("artist_ref"):
        if ref.startswith("dz:") and svc.deezer is not None:
            try:
                a = await svc.deezer.get_artist(split_ref(ref)[1])
                return None, {"ref": a.ref, "name": a.name}
            except (CatalogNotFound, *EXTERNAL_ERRORS) as e:
                log.info("wave artist %s unavailable from Deezer: %r", ref, e)

        try:
            async with session_scope() as s:
                a, _, _, pages = await artist_page.whole_artist(s, ref, include_sources=False)
                songs = list({t.ref: t for page in pages for t in page.top_tracks}.values())
                if not songs:
                    tracks = (await s.scalars(select(Track).join(TrackArtist).where(
                        TrackArtist.artist_id == a.hub_artist_id, Track.path.is_not(None), Track.personal_only.is_(False),
                    ).order_by(Track.id.desc()).limit(10))).all()
                    songs = [registered_track(t) for t in tracks]
        except HTTPException as e:
            raise WaveError(e.status_code, str(e.detail)) from e
        if not songs and not (a.ref.startswith("dz:") and svc.deezer is not None):
            raise WaveError(404, "Для этого исполнителя пока нет треков для волны")
        return None, {"ref": a.ref, "name": a.name, "songs": songs}
    if (nd_id := seed.get("nd_artist_id")) and user is not None:
        nd = auth.user_navidrome(user)
        try:
            name = (await nd.get_artist(nd_id)).get("name")
            if not name:
                raise WaveError(404, "Исполнитель не найден")
            songs = await _artist_songs(nd, nd_id, name)
        except WaveError:
            raise
        except EXTERNAL_ERRORS as e:
            raise WaveError(404, "Исполнитель не найден") from e
        finally:
            await nd.aclose()
        return None, {"ref": await _catalog_artist(name, songs), "name": name, "nd_artist_id": nd_id, "songs": songs}
    raise WaveError(400, "Нужен ref, nd_song_id, artist_ref или nd_artist_id")


async def clear_old(s: AsyncSession, now: datetime | None = None) -> int:
    """Sessions not asked for `KEEP`: their state becomes a summary (`CLEARED_KEYS`; the pool, the queue and the
    played tracks are heavy and no longer needed), the row and its `wave_items` stay for the history. Over already
    (`IDLE`): such a session answers 404 as before. Returns how many were cleared."""
    prune_inactive()
    now = now or utcnow()
    rows = list((await s.execute(select(WaveSession).where(WaveSession.updated_at < now - KEEP,
                                                           WaveSession.cleared_at.is_(None)))).scalars())
    for row in rows:
        old = row.state_json or {}
        row.state_json = {"cleared": True, **{k: old[k] for k in CLEARED_KEYS if k in old}}
        row.cleared_at = now
        if (rt := _rt.pop(row.id, None)) is not None:
            for t in (*rt.tasks, *rt.bg_tasks):
                t.cancel()
    return len(rows)


@dataclass
class _ContextSeed:
    title: str
    playlist_id: int | None
    tracks: list[CatalogTrack]
    context_keys: list[str]
    exclude_refs: set[str]
    exclude_fps: set[str]
    exclude_nds: set[str]


async def _resolve_seed_ref(ref: str) -> tuple[CatalogTrack | None, str | None]:
    """Resolve a single ref/nd/lib identifier to `(CatalogTrack, embedder_key)` for multi-seed autoplay."""
    if ref.startswith("nd:"):
        nd_id = ref[3:]
        async with session_scope() as s:
            t = (await s.execute(
                select(Track)
                .join(TrackFile, (TrackFile.track_id == Track.id) & TrackFile.main)
                .where(TrackFile.nd_song_id == nd_id)
                .limit(1)
            )).scalar_one_or_none()
        return (library_track(t), embedder.song_key(nd_id)) if t is not None else (None, embedder.song_key(nd_id))
    if ref.startswith("lib:") and ref[4:].isdigit():
        async with session_scope() as s:
            t = await s.get(Track, int(ref[4:]))
            if t is None:
                return None, None
            nd_id = (await s.execute(
                select(TrackFile.nd_song_id).where(TrackFile.track_id == t.id, TrackFile.main).limit(1)
            )).scalar_one_or_none()
        ct = registered_track(t)
        key = embedder.song_key(nd_id) if nd_id else (ct.ref if ct.source in STREAMING_CATALOGS else None)
        return ct, key
    if ref.partition(":")[0] in STREAMING_CATALOGS:
        ct = await track_records.catalog_track(ref)
        return ct, ref
    if ref.startswith("file:"):
        c = await listen.file_candidate(ref)
        if c is None or not c.artist.strip() or not c.title.strip():
            return None, None
        return CatalogTrack(
            ref=ref, source="file", id=c.provider_id, title=c.title, artist=c.artist,
            artists=[c.artist], album_title=c.album, duration_s=c.duration_s,
            explicit=c.explicit, cover_url=c.cover_url, cover_small_url=c.cover_url,
        ), None
    return None, None


async def _context_seed(seed: dict[str, object], user: User | None) -> _ContextSeed:
    """Resolve a finished playlist or multi-track queue into diverse seeds, embedder keys, and exclusions."""
    playlist_id = seed.get("playlist_id")
    raw_tracks_obj = seed.get("tracks")
    raw_tracks = [str(r) for r in raw_tracks_obj if r] if isinstance(raw_tracks_obj, list) else []
    raw_exclude_obj = seed.get("exclude")
    raw_exclude = [str(r) for r in raw_exclude_obj if r] if isinstance(raw_exclude_obj, list) else []
    title = str(seed.get("title") or "").strip()

    all_tracks: list[CatalogTrack] = []
    context_keys: list[str] = []
    exclude_refs: set[str] = set(raw_exclude) | set(raw_tracks)
    exclude_fps: set[str] = set()
    exclude_nds: set[str] = {r[3:] for r in exclude_refs if r.startswith("nd:")}

    if isinstance(playlist_id, int) and user is not None:
        async with session_scope() as s:
            p = await playlists.own(s, user.id, playlist_id)
            if p is not None:
                title = title or f"Похожие на «{p.name}»"
                rows = await playlists.items(s, p.id)
                tids = [t.id for _, t in rows]
                nd_by_tid: dict[int, str] = {}
                for k in range(0, len(tids), 500):
                    for tid, nd in (await s.execute(
                        select(TrackFile.track_id, TrackFile.nd_song_id)
                        .where(TrackFile.main, TrackFile.track_id.in_(tids[k:k + 500]), TrackFile.nd_song_id.is_not(None))
                    )).all():
                        if nd:
                            nd_by_tid[tid] = nd
                for _, t in rows:
                    nd = nd_by_tid.get(t.id)
                    if t.ref:
                        exclude_refs.add(t.ref)
                    exclude_refs.add(f"lib:{t.id}")
                    if nd:
                        exclude_nds.add(nd)
                        context_keys.append(embedder.song_key(nd))
                    elif t.ref and t.ref.partition(":")[0] in STREAMING_CATALOGS:
                        context_keys.append(t.ref)
                    if t.artist and t.title:
                        exclude_fps.add(fingerprint(t.artist, t.title))
                        all_tracks.append(library_track(t) if nd or (t.ref and t.ref.partition(":")[0] in STREAMING_CATALOGS)
                                          else registered_track(t))

    if raw_tracks:
        resolved = await asyncio.gather(*(_resolve_seed_ref(r) for r in list(dict.fromkeys(raw_tracks))[:24]))
        for ct, key in resolved:
            if key:
                context_keys.append(key)
            if ct is not None:
                exclude_refs.add(ct.ref)
                if ct.artist and ct.title:
                    exclude_fps.add(fingerprint(ct.artist, ct.title))
                    all_tracks.append(ct)

    # Also collect fingerprints for any excluded library tracks not already seen above.
    extra_lib_ids = [int(r[4:]) for r in exclude_refs if r.startswith("lib:") and r[4:].isdigit()]
    if extra_lib_ids:
        async with session_scope() as s:
            for t in (await s.scalars(select(Track).where(Track.id.in_(extra_lib_ids[:200])))).all():
                if t.artist and t.title:
                    exclude_fps.add(fingerprint(t.artist, t.title))
                if t.ref:
                    exclude_refs.add(t.ref)
            for nd in (await s.scalars(
                select(TrackFile.nd_song_id)
                .where(TrackFile.main, TrackFile.track_id.in_(extra_lib_ids[:200]), TrackFile.nd_song_id.is_not(None))
            )).all():
                if nd:
                    exclude_nds.add(nd)

    unique_tracks = list({t.ref: t for t in all_tracks if t.artist and t.title}.values())
    if not unique_tracks:
        raise WaveError(404, "Нет треков для подбора похожих")

    own_songs = [smart_order.OwnSong(t.ref, artist_key(t.artist)) for t in unique_tracks]
    chosen_refs = set(smart_order.choose_seeds(own_songs, random.Random(), newest_last=True, n=8))
    picked_tracks = [t for t in unique_tracks if t.ref in chosen_refs] or unique_tracks[:8]
    return _ContextSeed(
        title=title or "Похожие треки",
        playlist_id=playlist_id if isinstance(playlist_id, int) else None,
        tracks=picked_tracks,
        context_keys=list(dict.fromkeys(context_keys))[:200],
        exclude_refs=exclude_refs,
        exclude_fps=exclude_fps,
        exclude_nds=exclude_nds,
    )


async def start(user: User, seed: dict[str, Any] | None, mode: str | None, *, autoplay: bool = False,
                origin: str | None = None, client: str | None = None, restart_of: str | None = None,
                request: dict[str, Any] | None = None,
                tag_filter: Mapping[str, str] | None = None) -> Batch:
    """A new session. `origin`, `client`, `restart_of` and `request` (the start's body as it came) are kept for the
    analytics only."""

    t_start = time.monotonic()
    cfg = get_settings().cfg.mixes
    prune_inactive()
    _schedule_clear_old()
    async with session_scope() as s:
        mode = mode or (await settings_of(s, user.id)).mode
    ctx_seed: _ContextSeed | None = None
    seed_track: CatalogTrack | None = None
    seed_artist: dict[str, Any] | None = None
    if seed and (seed.get("tracks") or seed.get("playlist_id") is not None):
        ctx_seed = await _context_seed(seed, user)
    elif seed:
        seed_track, seed_artist = await _seed(seed, user)
    async with session_scope() as s:
        profile, prepared = await build_cached_profile(s, user, model=cfg.taste_model)
    if isinstance(profile, V2Profile) and not prepared:
        await prepare(profile)
        cache_prepared_profile(user.id, cfg.taste_model, profile)
    seeds: list[TasteTrack] = []
    if seed_track is None and seed_artist is None and ctx_seed is None:
        if isinstance(profile, V2Profile):
            seeds = await select_seeds(profile, cfg.seeds)
        else:
            seeds = profile.seeds(cfg.seeds) or await taste_select.cold_seeds(profile, cfg.seeds)
        if profile.empty or not seeds:
            raise WaveError(409, "Волне не от чего оттолкнуться: послушайте что-нибудь или выберите исполнителей")
    sid = uuid.uuid4().hex[:16]
    state = State(
        taste_model=cfg.taste_model,
        download_finished=not autoplay,
        event_prefix="continuous" if autoplay else "wave",
        context_keys=ctx_seed.context_keys if ctx_seed else [],
        tag_filter=dict(tag_filter or {}),
    )
    rt = Runtime(
        user_id=user.id, mode=mode, state=state, profile=profile,
        download_finished=not autoplay,
    )
    rt.state.seeds_used = [t.key for t in seeds]
    rt.state.seed_artist = artist_key(seed_artist["name"]) if seed_artist else None
    rt.state.seed_year = seed_track.release_date.year if (seed_track and seed_track.release_date) else None
    if seed_track is not None:
        rt.seed_vector_keys = [seed_track.ref]
    elif ctx_seed is not None:
        rt.seed_vector_keys = list(ctx_seed.context_keys[:8])
    elif seeds:
        rt.seed_vector_keys = [t.key for t in seeds[:8] if t.key]
    if ctx_seed is not None:
        rt.state.heard.update(ctx_seed.exclude_fps)
        rt.state.offered.update(f"name:{fp}" for fp in ctx_seed.exclude_fps)
        rt.state.offered.update(f"nd:{nd}" for nd in ctx_seed.exclude_nds)
        excl_refs, excl_nds, excl_fps = ctx_seed.exclude_refs, ctx_seed.exclude_nds, ctx_seed.exclude_fps
        rt.blocked = lambda c: (
            c.track.ref in excl_refs
            or (c.nd_song_id is not None and c.nd_song_id in excl_nds)
            or (c.library_track_id is not None and f"lib:{c.library_track_id}" in excl_refs)
            or fp_of(c) in excl_fps
        )
    if ctx_seed is not None:
        seed_json: dict[str, object] | None = {"title": ctx_seed.title}
    elif seed_track is not None:
        seed_json = {"ref": seed_track.ref, "artist": seed_track.artist, "title": seed_track.title}
    elif seed_artist is not None:
        seed_json = {k: v for k, v in (("artist_ref", seed_artist.get("ref")), ("artist", seed_artist["name"]),
                                       ("nd_artist_id", seed_artist.get("nd_artist_id"))) if v}
    else:
        seed_json = None
    async with session_scope() as s:
        s.add(WaveSession(id=sid, user_id=user.id, mode=mode, seed_json=seed_json, state_json={}, origin=origin,
                          client=client, restart_of=restart_of, taste_model=cfg.taste_model, request_json=request))
    _rt[sid] = rt
    async with rt.lock:
        first = None
        if seed_track is not None and not autoplay:
            first = candidates.Cand(track=seed_track, gens={"seed": 0})
            await build.link_library({seed_track.ref: first})
            if _disliked(first, profile):
                first = None
            else:
                first.familiar = build.keep(first, profile, cfg) and first.familiar
                first.score = build.score(first, weights(), profile)
        if first is not None:
            rt.state.heard.add(fp_of(first))  # the radios' copies of the seed stay out
        elif seed_track is not None and autoplay:
            rt.state.heard.add(fingerprint(seed_track.artist, seed_track.title))
        if ctx_seed is not None:
            exclude_keys = set(ctx_seed.context_keys) | {f"nd:{nd}" for nd in ctx_seed.exclude_nds}
            gens = context_seed.context_generators(
                profile,
                [wave_sources.taste_of(t) for t in ctx_seed.tracks],
                seed_keys=ctx_seed.context_keys,
                exclude_keys=exclude_keys,
                include_stash=False,
            )
        else:
            def _on_tail(_name: str, coro_fn) -> None:
                wave_pool.attach_late(sid, rt, asyncio.create_task(coro_fn()))

            hook_token = wave_sources.tail_hook.set(_on_tail)
            try:
                gens = wave_sources.generators(profile, seed_track, seed_artist, seeds)
            finally:
                wave_sources.tail_hook.reset(hook_token)
            if "lastfm_similar" in gens and not await sources.lastfm_configured():
                gens.pop("lastfm_similar", None)
                rt.state.gens["lastfm_similar"] = {
                    "tracks": 0, "seconds": 0.0, "error": "Last.fm не подключён", "off": True,
                }
            if "yandex_wave" in gens:
                yw_enabled = cfg.yandex_wave_enabled and cfg.weights.get("yandex_wave", 0.35) > 0
                if not yw_enabled or not await build.yandex_token(user.id):
                    gens.pop("yandex_wave", None)
                    reason = "Моя волна Яндекса выключена" if not yw_enabled else "нет токена Яндекса"
                    rt.state.gens["yandex_wave"] = {"tracks": 0, "seconds": 0.0, "error": reason, "off": True}

        accurate = [k for k in ("ytm_radio", "yandex_similar") if k in gens]

        def _ready() -> bool:
            if len(rt.state.pool) < 4 * BATCH:
                return False
            if accurate and not (
                any(rt.state.gens.get(k, {}).get("tracks", 0) > 0 for k in accurate)
                or all(k in rt.state.gens for k in accurate)
            ):
                return False
            if seed_track is not None or seed_artist is not None or ctx_seed is not None:
                return True
            return sum(not c.familiar for c in rt.state.pool.values()) >= 2 * BATCH

        gather_wait_s = min(get_settings().wave_wait_s, START_GATHER_MAX_S)
        await wave_pool.gather(sid, rt, list(gens.items()), _ready, wait_s=gather_wait_s)
        rem_warm_s = max(0.0, START_BUDGET_S - (time.monotonic() - t_start))
        await warm_initial_vectors(rt, timeout_s=min(2.0, rem_warm_s))
        tracks = await _hand_out(sid, rt, set(), first)
        pending = bool(rt.tasks)
    return Batch(sid, title_of(seed_json), mode, seed_json, tracks, pending, tag_filter=dict(rt.state.tag_filter))


async def next_batch(user: User, sid: str, played: list[Any], queued: list[str],
                     *, mode: str | None = None, tag_filter: Mapping[str, str] | None = None) -> Batch:
    rt = await _runtime(sid, user)
    if not rt.state.pool and rt.tasks:  # nothing to pick from yet: the sources still answer (outside the lock)
        await asyncio.wait(set(rt.tasks), timeout=get_settings().wave_wait_s)
    async with rt.lock:
        prefix = rt.state.event_prefix
        async with session_scope() as s:
            recorded, events = await record(s, sid, user.id, played, prefix=prefix)
            if rt.state.taste_model == "v2":
                events = list((await s.execute(select(PlayEvent).where(PlayEvent.user_id == user.id,
                    PlayEvent.context == f"{prefix}:{sid}", PlayEvent.ts <= utcnow())
                    .order_by(PlayEvent.ts, PlayEvent.id))).scalars())
            row = await s.get(WaveSession, sid)
            seed_json = row.seed_json if row else None
            if mode is not None and mode != rt.mode:
                rt.mode = mode
                if row is not None:
                    row.mode = mode
            if tag_filter is not None:
                rt.state.tag_filter = dict(tag_filter)
            if row is not None:
                row.next_calls = (row.next_calls or 0) + 1
        await _profile(rt, user)  # Must follow the event transaction, including external state changes.
        await learn(sid, rt, events)
        st = rt.state
        if len(st.pool) < POOL_LOW:
            _refill(sid, rt)
        tracks = await _hand_out(sid, rt, {q for q in queued if q in st.out})
        pending = bool(rt.tasks)
    return Batch(sid, title_of(seed_json), rt.mode, seed_json, tracks, pending, recorded,
                 tag_filter=dict(rt.state.tag_filter))


async def _hand_out(sid: str, rt: Runtime, queued: set[str], first: candidates.Cand | None = None) -> list[candidates.Cand]:
    """Pick the next queue, keeping still-queued offers eligible. Remember the discarded offers for delayed events."""

    assert rt.profile is not None
    st = rt.state
    if isinstance(rt.profile, V2Profile):
        cfg = get_settings().cfg.mixes
        for pool in (st.pool, st.out):
            for ref, c in list(pool.items()):
                if not build.keep(c, rt.profile, cfg):
                    del pool[ref]
        _session_weights(st, rt.profile, rt.cand_tags)
        await attach_signals(rt)
    values: dict[str, float] = {}
    tracks = pick(
        st, rt.profile, rt.mode, await _vectors(rt, queued), queued=queued, first=first, values=values,
        cand_tags=rt.cand_tags if isinstance(rt.profile, V2Profile) else None,
        artist_match=rt.artist_match if isinstance(rt.profile, V2Profile) else None,
        seed_keys=rt.seed_vector_keys if isinstance(rt.profile, V2Profile) else (),
        collab_scores=rt.collab_scores if isinstance(rt.profile, V2Profile) else None,
    )
    for c in tracks:
        st.offered.update(_recording_keys(c))
        st.out.pop(c.track.ref, None)
        st.out[c.track.ref] = c
    st.pool = {ref: c for ref, c in st.pool.items() if st.offered.isdisjoint(_recording_keys(c))}
    if len(st.out) > HISTORY_MAX:
        st.out = dict(list(st.out.items())[-HISTORY_MAX:])
    await _save(sid, rt)
    try:  # its own transaction after the state's: a failure here never costs the wave its answer or its state
        async with session_scope() as s:
            await save_items(s, sid, rt.user_id, tracks, values)
    except (SQLAlchemyError, OSError, RuntimeError):
        log.exception("wave %s: handed out tracks not recorded", sid)
    stream = [c.track.ref for c in tracks if not c.nd_song_id and c.track.source != "nd"]
    if stream:
        ahead.prefetch(rt.user_id, stream)
    # the light copies for a metered network (app.light): library songs plain, the others after their files load
    listen.warm_light([f"nd:{c.nd_song_id}" if c.nd_song_id else c.track.ref for c in tracks
                       if c.nd_song_id or c.track.source != "nd"])
    return tracks


async def save_items(s: AsyncSession, sid: str, user_id: int, tracks: list[candidates.Cand],
                     values: dict[str, float], now: datetime | None = None) -> None:
    """What the wave handed out into `wave_items`: a track new to the session gets the next
    position; one handed out again because the client still has it queued counts once more,
    with its latest score, closeness and value."""
    if not tracks:
        return
    now = now or utcnow()
    refs = [c.track.ref for c in tracks]
    have = set((await s.execute(select(WaveItem.ref).where(WaveItem.session_id == sid,
                                                          WaveItem.ref.in_(refs)))).scalars())
    nxt = (await s.execute(select(func.coalesce(func.max(WaveItem.position) + 1, 0))
                           .where(WaveItem.session_id == sid))).scalar_one()
    rows = []
    for c in tracks:
        ref = c.track.ref
        rows.append(dict(session_id=sid, user_id=user_id, first_handed_at=now, last_handed_at=now, handed_count=1,
                         position=-1 if ref in have else nxt, ref=ref, nd_song_id=c.nd_song_id, key=c.key,
                         artist=(c.track.artist or "")[:256], title=(c.track.title or "")[:256],
                         generator=top_generator(c)[:32], gens=dict(c.gens), familiar=c.familiar,
                         score=c.score, sim=c.sim, value=values.get(ref)))
        if ref not in have:
            have.add(ref)
            nxt += 1
    q = insert(WaveItem).values(rows)
    await s.execute(q.on_conflict_do_update(index_elements=["session_id", "ref"], set_={
        "handed_count": WaveItem.handed_count + 1, "last_handed_at": q.excluded.last_handed_at,
        "score": q.excluded.score, "sim": q.excluded.sim, "value": q.excluded.value}))


async def settle(sid: str) -> None:
    """Waits for the session's background sources (tests)."""
    rt = _rt.get(sid)
    while rt is not None and rt.tasks:
        tasks = list(rt.tasks)
        await asyncio.gather(*tasks, return_exceptions=True)
        # gather() can finish synchronously for done tasks, before their discard callbacks run.
        # Remove this completed snapshot ourselves; tasks spawned while awaiting remain tracked.
        rt.tasks.difference_update(tasks)


async def reset() -> None:
    """Forget the sessions in memory and stop their tasks (shutdown, tests): they load from the database again."""
    global _last_clear_at, _clear_task
    if _clear_task is not None:
        _clear_task.cancel()
        _clear_task = None
    _last_clear_at = 0.0
    for rt in _rt.values():
        for t in (*rt.tasks, *rt.bg_tasks):
            t.cancel()
    _rt.clear()


def generator_title(name: str) -> str:
    return TITLES.get(name) or build.GENERATOR_TITLES.get(name, name)


def top_generator(c: candidates.Cand) -> str:
    w = weights()
    return max(c.gens, key=lambda g: w.get(g, 0.5) / math.log2(c.gens[g] + 2)) if c.gens else "seed"
