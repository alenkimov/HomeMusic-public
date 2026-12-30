"""Recommendations for the bottom of a user playlist («На основе этого плейлиста»).

Reuses the shared context generators (`app.mixes.context_seed`: external radios + `library_audio_nn`),
multi-facet v2 audio scoring against the playlist's tracks, and MMR diversity selection.
Empty playlists receive no recommendations.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import random
import time
from collections import OrderedDict
from dataclasses import dataclass, field

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app import playlists
from app.catalog import track_records
from app.catalog.models import CATALOGS, CatalogTrack
from app.catalog.registry import library_track as registered_track
from app.config import get_settings
from app.db import session_scope
from app.library import catalog_tracks
from app.matching.normalize import fingerprint
from app.mixes import build, candidates, context_seed, embedder, smart_order, wave_pool, wave_sources
from app.mixes.resolve import library_track
from app.mixes.taste import TasteTrack, artist_key
from app.mixes.taste_build import build_profile
from app.mixes.taste_math import V2Profile
from app.mixes.taste_select import prepare
from app.models.accounts import User
from app.models.base import utcnow
from app.models.library import Track, TrackFile
from app.models.mixes import SmartHidden

log = logging.getLogger(__name__)

CACHE_MAX = 128
CACHE_TTL_S = 6 * 3600
PLAYLIST_SOUND = 3.0
POOL_MAX = 100
DEFAULT_LIMIT = 10
MAX_PER_ARTIST_PAGE = 2


@dataclass
class _Pool:
    sig: str
    built_at: float
    cands: list[candidates.Cand]
    scores: dict[str, float]
    vectors: dict[str, list[float]]
    by_ref: dict[str, CatalogTrack]
    shown: set[str] = field(default_factory=set)


@dataclass
class RecBatch:
    tracks: list[candidates.Cand]
    has_more: bool


_cache: OrderedDict[tuple[int, int], _Pool] = OrderedDict()


def reset_cache() -> None:
    """Clear in-memory recommendation pools (tests, shutdown)."""
    _cache.clear()


def _sig(track_ids: list[int]) -> str:
    raw = ",".join(str(tid) for tid in track_ids).encode()
    return hashlib.sha1(raw).hexdigest()[:16]


def _remember_pool(key: tuple[int, int], pool: _Pool) -> None:
    _cache[key] = pool
    _cache.move_to_end(key)
    while len(_cache) > CACHE_MAX:
        _cache.popitem(last=False)


def _playlist_taste_track(t: Track, nd_song_id: str | None) -> TasteTrack | None:
    if not t.artist or not t.title:
        return None
    if t.ref and t.ref.partition(":")[0] in CATALOGS:
        ct = library_track(t)
    elif nd_song_id:
        ct = CatalogTrack(
            ref=f"nd:{nd_song_id}", source="nd", id=nd_song_id, title=t.title,
            artist=t.artist, artists=[t.artist], album_title=t.album, duration_s=t.duration_s,
        )
    else:
        ct = registered_track(t)
    return wave_sources.taste_of(ct)


async def _playlist_members(
    s: AsyncSession, playlist_id: int,
) -> tuple[list[tuple[Track, str | None]], set[int], set[str], set[str], set[str]]:
    rows = await playlists.items(s, playlist_id)
    tracks = [t for _, t in rows]
    track_ids = [t.id for t in tracks]
    nd_by_tid: dict[int, str] = {}
    for k in range(0, len(track_ids), 500):
        for tid, nd in (await s.execute(
            select(TrackFile.track_id, TrackFile.nd_song_id)
            .where(TrackFile.main, TrackFile.track_id.in_(track_ids[k:k + 500]), TrackFile.nd_song_id.is_not(None))
        )).all():
            if nd:
                nd_by_tid[tid] = nd
    paired = [(t, nd_by_tid.get(t.id)) for t in tracks]
    own_tids = set(track_ids)
    own_refs = {t.ref for t in tracks if t.ref} | {f"lib:{t.id}" for t in tracks}
    own_nds = {nd for _, nd in paired if nd}
    own_fps = {fingerprint(t.artist, t.title) for t in tracks if t.artist and t.title}
    return paired, own_tids, own_refs, own_nds, own_fps


async def _hidden_fps(s: AsyncSession, user_id: int, playlist_id: int) -> set[str]:
    return set((await s.execute(
        select(SmartHidden.fingerprint).where(
            SmartHidden.user_id == user_id,
            SmartHidden.context == f"playlist:{playlist_id}",
        )
    )).scalars())


async def _build_pool(
    user: User,
    playlist_id: int,
    paired: list[tuple[Track, str | None]],
    own_tids: set[int],
    own_refs: set[str],
    own_nds: set[str],
    own_fps: set[str],
    hidden: set[str],
    rng: random.Random,
) -> _Pool:
    cfg = get_settings().cfg.mixes
    async with session_scope() as s:
        profile = await build_profile(s, user, model=cfg.taste_model)
    if isinstance(profile, V2Profile):
        await prepare(profile)

    own_songs = [smart_order.OwnSong(str(t.id), artist_key(t.artist) if t.artist else "") for t, _ in paired]
    seed_ids = set(smart_order.choose_seeds(own_songs, rng, newest_last=True))
    seeds: list[TasteTrack] = []
    for t, nd in paired:
        if str(t.id) in seed_ids and (tt := _playlist_taste_track(t, nd)) is not None:
            seeds.append(tt)

    seed_keys: list[str] = []
    for t, nd in paired:
        if nd:
            seed_keys.append(embedder.song_key(nd))
        elif t.ref and t.ref.partition(":")[0] in CATALOGS:
            seed_keys.append(t.ref)
    exclude_keys: set[str] = set(seed_keys) | {embedder.song_key(nd) for nd in own_nds} | own_refs
    gens = context_seed.context_generators(
        profile, seeds, seed_keys=seed_keys, exclude_keys=exclude_keys, include_stash=True,
    )
    results = await build.run_generators(gens)
    merged = build.merge(results)
    await build.link_library(merged)

    def blocked(c: candidates.Cand) -> bool:
        fp = fingerprint(c.track.artist, c.track.title)
        return (
            (c.library_track_id is not None and c.library_track_id in own_tids)
            or c.track.ref in own_refs
            or (c.nd_song_id is not None and c.nd_song_id in own_nds)
            or fp in own_fps
            or fp in hidden
        )

    kept = [c for c in merged.values() if not blocked(c) and build.keep(c, profile, cfg)]
    weights = wave_pool.weights()
    for c in kept:
        c.score = build.score(c, weights, profile)
    kept.sort(key=lambda c: -c.score)
    top = kept[:POOL_MAX]

    psim, missing, geom = await context_seed.context_similarity(seed_keys, [c.key for c in top])
    vectors: dict[str, list[float]] = {}
    if geom is not None and embedder.configured():
        try:
            async with embedder.EmbedderClient() as client:
                vecs = await client.vectors_v2([c.key for c in top], geom)
                vectors = vecs.vectors
        except embedder.EmbedderDown as e:
            log.debug("playlist_recs: vectors_v2 unavailable: %r", e)
        # Queue missing 30s previews in background for future refreshes without blocking.
        by_key = {c.key: c for c in top}
        todo = [by_key[k] for k in missing if k in by_key and by_key[k].track.source in build.PREVIEW_SOURCES][:30]
        if todo:
            urls = await asyncio.gather(*(build.preview_for_embed(c.track) for c in todo))
            items = [{"key": c.key, "url": u} for c, u in zip(todo, urls, strict=True) if u]
            if items:
                try:
                    async with embedder.EmbedderClient() as client:
                        await client.embed(items)
                except embedder.EmbedderDown as e:
                    log.debug("playlist_recs: preview enqueue skipped: %r", e)

    known_psims = sorted(psim.values())
    neutral = known_psims[len(known_psims) // 2] if known_psims else 0.0
    scores: dict[str, float] = {}
    for c in top:
        if c.key in psim:
            c.sim = psim[c.key]
        scores[c.track.ref] = c.score + PLAYLIST_SOUND * psim.get(c.key, neutral)

    return _Pool(
        sig=_sig([t.id for t, _ in paired]),
        built_at=time.monotonic(),
        cands=top,
        scores=scores,
        vectors=vectors,
        by_ref={c.track.ref: c.track for c in top},
    )


async def recommend(
    s: AsyncSession,
    user: User,
    playlist_id: int,
    *,
    limit: int = DEFAULT_LIMIT,
    refresh: bool = False,
    exclude: list[str] | None = None,
    rng: random.Random | None = None,
) -> RecBatch:
    """Return up to `limit` recommended tracks for a non-empty user playlist."""
    paired, own_tids, own_refs, own_nds, own_fps = await _playlist_members(s, playlist_id)
    if not paired:
        return RecBatch(tracks=[], has_more=False)
    hidden = await _hidden_fps(s, user.id, playlist_id)
    sig = _sig([t.id for t, _ in paired])
    key = (user.id, playlist_id)
    now = time.monotonic()
    pool = _cache.get(key)
    stale = pool is None or pool.sig != sig or (now - pool.built_at) > CACHE_TTL_S

    def eligible(p: _Pool, skip_refs: set[str]) -> list[candidates.Cand]:
        out: list[candidates.Cand] = []
        for c in p.cands:
            fp = fingerprint(c.track.artist, c.track.title)
            if (
                c.track.ref in skip_refs
                or (c.library_track_id is not None and c.library_track_id in own_tids)
                or c.track.ref in own_refs
                or (c.nd_song_id is not None and c.nd_song_id in own_nds)
                or fp in own_fps
                or fp in hidden
            ):
                continue
            out.append(c)
        return out

    extra_exclude = set(exclude or ())
    if not stale and pool is not None:
        _cache.move_to_end(key)
        skip = (pool.shown | extra_exclude) if refresh else extra_exclude
        avail = eligible(pool, skip)
        if refresh and len(avail) < limit:
            stale = True

    if stale:
        pool = await _build_pool(
            user, playlist_id, paired, own_tids, own_refs, own_nds, own_fps, hidden, rng or random.Random(),
        )
        _remember_pool(key, pool)
        avail = eligible(pool, extra_exclude)
        if not avail and extra_exclude:
            avail = eligible(pool, set())
    else:
        assert pool is not None
        avail = eligible(pool, (pool.shown | extra_exclude) if refresh else extra_exclude)

    picked = context_seed.mmr_select(
        avail, pool.scores, pool.vectors, limit=limit, max_per_artist=MAX_PER_ARTIST_PAGE,
    )
    pool.shown.update(c.track.ref for c in picked)
    left = [c for c in avail if c.track.ref not in pool.shown]
    return RecBatch(tracks=picked, has_more=len(left) > 0 or len(pool.cands) > len(picked))


async def resolve_track(s: AsyncSession, user: User, playlist_id: int, ref: str) -> Track | None:
    """Resolve a recommended track `ref` into a Hub `Track` (creating one from catalog if needed)."""
    if ref.startswith("lib:") and ref[4:].isdigit():
        return await s.get(Track, int(ref[4:]))
    if ref.startswith("nd:"):
        nd_id = ref[3:]
        row = (await s.execute(
            select(Track)
            .join(TrackFile, (TrackFile.track_id == Track.id) & TrackFile.main)
            .where(TrackFile.nd_song_id == nd_id)
            .limit(1)
        )).scalar_one_or_none()
        return row
    pool = _cache.get((user.id, playlist_id))
    ct = pool.by_ref.get(ref) if pool is not None else None
    if ct is None and ref.partition(":")[0] in CATALOGS:
        ct = await track_records.catalog_track(ref)
    if ct is None:
        return None
    return await catalog_tracks.of_catalog(s, ct, user_id=user.id)


def mark_taken(user_id: int, playlist_id: int, ref: str, fp: str = "") -> None:
    """Drop an added or hidden track from the cached recommendation pool."""
    pool = _cache.get((user_id, playlist_id))
    if pool is None:
        return
    pool.cands = [
        c for c in pool.cands
        if c.track.ref != ref and (not fp or fingerprint(c.track.artist, c.track.title) != fp)
    ]
    pool.shown.add(ref)


async def hide_track(
    s: AsyncSession, user_id: int, playlist_id: int, *, ref: str, artist: str, title: str,
) -> None:
    """Hide a recommendation from this playlist permanently (`smart_hidden`)."""
    pool = _cache.get((user_id, playlist_id))
    cached_track = pool.by_ref.get(ref) if pool is not None else None
    a = artist or (cached_track.artist if cached_track else "")
    t = title or (cached_track.title if cached_track else "")
    fp = fingerprint(a, t) if a and t else ref.casefold()
    await s.execute(
        insert(SmartHidden).values(
            user_id=user_id,
            context=f"playlist:{playlist_id}",
            fingerprint=fp[:1024],
            ref=ref[:64],
            artist=a[:256],
            title=t[:256],
            created_at=utcnow(),
        ).on_conflict_do_nothing(index_elements=["user_id", "context", "fingerprint"])
    )
    mark_taken(user_id, playlist_id, ref, fp)
