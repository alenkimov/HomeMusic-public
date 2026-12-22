"""«Моя волна»: picking the next tracks from the pool by taste, by what was just heard, by mode."""

from __future__ import annotations

import asyncio
import logging
import math
import time
from datetime import datetime

from sqlalchemy import JSON, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.catalog.models import CatalogTrack
from app.config import get_settings
from app.db import session_scope
from app.favorites import fold
from app.jobs.download_meta import meta_from_catalog, query_from_track
from app.jobs.queue import enqueue, notify
from app.library.owned import ACTIVE_STATUSES, find_owned
from app.mixes import build, candidates, context_seed, embedder, wave_pool, wave_sources
from app.mixes.taste import EARLY_SKIP_S, Profile, artist_keys_of, heard_seconds, skip_weight
from app.mixes.taste_build import build_profile
from app.mixes.taste_math import V2Profile, saturation
from app.mixes.taste_select import geometry_scores
from app.mixes.taste_snapshot import Subject, TasteEvent
from app.mixes.wave_pool import weights
from app.mixes.wave_state import (
    ARTIST_GAP,
    ASK_AGAIN_S,
    BATCH,
    CONTEXT_SOUND_WEIGHT,
    DISCOVER_LONG_TAIL,
    EMBED_NEW,
    FAMILIAR_ARTIST_GAP,
    HISTORY_MAX,
    KEEP,
    LIKED_DAMPING,
    LIKED_GAP,
    PLAY_KINDS,
    POPULAR_BOOST,
    QUEUED_BONUS,
    SEED_ARTIST_GAP,
    SESSION_RADIO,
    SIGNALS_MAX,
    SKIP_ARTIST_PENALTY,
    SKIP_GAP_STEP,
    SKIP_MUTE_GAP,
    SOUND_WEIGHT,
    VECTORS_TOP,
    WAVE_MODES,
    Played,
    Runtime,
    State,
    _recording_keys,
    fp_of,
    played_artist_keys,
)
from app.models.accounts import User
from app.models.base import utcnow
from app.models.downloads import DownloadBatch, DownloadItem
from app.models.mixes import WaveSession
from app.models.plays import PlayEvent

log = logging.getLogger(__name__)

INITIAL_EMBED_TOP = 15
INITIAL_EMBED_WAIT_S = 2.0
INITIAL_EMBED_POLL_S = 0.25


def _center(keys: list[str], vectors: dict[str, list[float]]) -> list[float] | None:
    vs = [vectors[k] for k in keys if vectors.get(k)]
    if not vs:
        return None
    c = [sum(x) / len(vs) for x in zip(*vs, strict=False)]
    n = math.sqrt(sum(x * x for x in c)) or 1.0
    return [x / n for x in c]


def _weighted_center(weights: dict[str, float], vectors: dict[str, list[float]]) -> list[float] | None:
    rows = [(vectors[k], weight) for k, weight in weights.items() if k in vectors and weight > 0]
    if not rows:
        return None
    center = [sum(v[i] * weight for v, weight in rows) for i in range(len(rows[0][0]))]
    norm = math.sqrt(sum(x * x for x in center))
    return [x / norm for x in center] if norm > 1e-12 else None


def _signal_artists(data: dict) -> tuple[str, ...]:
    t = data.get("track") or {}
    keys = artist_keys_of(t.get("artist"), t.get("artists"), t.get("title"))
    primary = data.get("artist") or ""
    if primary and primary not in keys:
        return (primary, *keys)
    return keys or ((primary,) if primary else ())


def _session_weights(st: State, profile: V2Profile) -> None:
    events, by_id, positives, negative, skips = [], {}, {}, [], {}
    for eid, data in sorted(st.signals.items(), key=lambda x: (x[1]["ts"], x[0])):
        values = {k: data[k] for k in TasteEvent.__dataclass_fields__ if k in data}
        values["ts"] = datetime.fromisoformat(values["ts"])
        values["received_at"] = datetime.fromisoformat(values["received_at"])
        e = TasteEvent(**values)
        t = profile.find(ref=e.ref, nd_song_id=e.nd_song_id)
        key = t.key if t else data["key"]
        artists = _signal_artists(data)
        events.append(e)
        by_id[eid] = key, artists
        if e.reverts_event_id:
            continue
        if e.kind == "finish":
            positives[key] = positives.get(key, 0) + 2
        elif e.kind == "skip":
            heard = heard_seconds(e.position_s, e.listened_ms)
            if heard is not None:
                if heard < EARLY_SKIP_S:
                    negative.append(key)
                    for artist in artists:
                        skips[artist] = skips.get(artist, 0) + 1
                else:
                    positives[key] = positives.get(key, 0) + skip_weight(heard, e.duration_s or data.get("length"))
    subjects = [Subject(x.target_type, tuple(x.aliases), x.ref, x.nd_id, x.data or {})
                for x in profile.favorite_states.values()]
    for state in fold(events, subjects).values():
        if not state.liked:
            continue
        key, _ = by_id[state.event.event_id]
        current = profile.find(ref=state.ref, nd_song_id=state.nd_id)
        # A fresh global unlike removes only the session like, never finish/late-skip evidence.
        journalled = any(x.target_type == "track" and
                         ((state.ref and x.ref == state.ref) or (state.nd_id and x.nd_id == state.nd_id))
                         for x in profile.favorite_states.values())
        if not journalled or (current and current.liked):
            positives[key] = positives.get(key, 0) + 1
    explicit = {}
    for e in events:
        if e.kind in ("dislike", "undislike"):
            explicit[by_id[e.event_id][0]] = e
    for key, e in explicit.items():
        if e.kind == "dislike":
            negative.append(key)
            for artist in by_id[e.event_id][1]:
                skips[artist] = skips.get(artist, 0) + 1
    st.positive_weights = {key: saturation(value) for key, value in positives.items() if value > 0}
    st.pos = list(st.positive_weights)[-SIGNALS_MAX:]
    st.positive_weights = {key: st.positive_weights[key] for key in st.pos}
    st.neg = list(dict.fromkeys(reversed(negative)))[:SIGNALS_MAX]
    st.skips = skips


async def _learn_v2(sid: str, rt: Runtime, events: list[PlayEvent]) -> None:
    st, liked = rt.state, []
    assert isinstance(rt.profile, V2Profile)
    for e in events:
        if e.user_id != rt.user_id or not e.event_id or e.event_id in st.seen:
            continue
        # Future/delayed events remain unconsumed until their occurrence time arrives.
        if e.ts > utcnow() or (e.client or "").lower().endswith("-debug"):
            continue
        st.seen.add(e.event_id)
        if (e.target_type or "track") != "track":
            continue
        matched = _match(st, e.ref, e.nd_song_id)
        if matched is None:
            old = next((d for d in reversed(list(st.signals.values())) if
                        (e.ref and d.get("ref") == e.ref) or
                        (e.nd_song_id and d.get("nd_song_id") == e.nd_song_id)), None)
            if old is None:
                continue
            matched = "signal", Played(old["ref"], old.get("nd_song_id"), old["key"], old["artist"],
                                        bool(old.get("familiar")), track=old.get("track"))
        x = matched[1]
        if isinstance(x, candidates.Cand):
            x = _start(st, x) if e.kind in PLAY_KINDS else _as_played(x)
        if e.kind in ("skip", "finish"):
            x.kind, x.position_s = e.kind, e.position_s
        values = {k: getattr(e, k) for k in TasteEvent.__dataclass_fields__}
        values["ts"], values["received_at"] = e.ts.isoformat(), e.received_at.isoformat()
        st.signals[e.event_id] = {**values, "key": x.key, "artist": x.artist,
                                  "length": (x.track or {}).get("duration_s"), "track": x.track,
                                  "familiar": x.familiar}
        if e.kind in ("finish", "like") and not e.reverts_event_id:
            liked.append(x)
            if e.kind == "finish":
                await download_played(sid, rt, x)
    _session_weights(st, rt.profile)
    radios = []
    for x in liked:
        if x.ref not in st.radios and x.track:
            st.radios.append(x.ref)
            track = CatalogTrack.model_validate(x.track)
            radios.append((SESSION_RADIO, lambda track=track: wave_sources.radio_of(track)))
    wait_s = min(get_settings().wave_wait_s, 1.0) if len(st.pool) >= 4 * BATCH else None
    await wave_pool.gather(sid, rt, radios, lambda: False, wait_s=wait_s)


def _context_neutral(st: State) -> float:
    if not st.context_psim:
        return 0.0
    vals = sorted(st.context_psim.values())
    return vals[len(vals) // 2]


def _artist_skips(c: candidates.Cand, st: State) -> int:
    return max((st.skips.get(a, 0) for a in c.artist_keys), default=0)


def _is_liked(c: candidates.Cand, p: Profile) -> bool:
    t = c.track
    ref = t.ref if t.source in build.CATALOGS else None
    known = p.find(ref=ref, nd_song_id=c.nd_song_id, fp=fp_of(c))
    if known is not None and known.liked:
        return True
    return bool(c.gens) and set(c.gens) <= {"favorites", "stash"}


def _played_is_liked(x: Played, p: Profile) -> bool:
    known = p.find(ref=x.ref, nd_song_id=x.nd_song_id)
    return bool(known and known.liked)


def _required_gap(c: candidates.Cand, st: State) -> int:
    keys = c.artist_keys
    if st.seed_artist and st.seed_artist in keys:
        base = SEED_ARTIST_GAP
    elif c.familiar:
        base = FAMILIAR_ARTIST_GAP
    else:
        base = ARTIST_GAP
    skips = _artist_skips(c, st)
    if skips >= 2:
        return max(base, SKIP_MUTE_GAP)
    if skips == 1:
        return base + SKIP_GAP_STEP
    return base


def value(c: candidates.Cand, st: State, vectors: dict[str, list[float]], pos: list[float] | None,
          neg: list[float] | None, queued: bool = False, context_neutral: float | None = None,
          *, mode: str = "normal", liked: bool = False) -> float:
    """The mix's score, minus the session's early skips of any artist on the track, plus closeness by sound to what
    the session liked minus to what it skipped, multi-facet closeness in autoplay, and mode-specific nudges."""
    v = c.score - SKIP_ARTIST_PENALTY * _artist_skips(c, st) + (QUEUED_BONUS if queued else 0.0)
    if st.context_psim:
        neutral = _context_neutral(st) if context_neutral is None else context_neutral
        v += CONTEXT_SOUND_WEIGHT * st.context_psim.get(c.key, neutral)
    if mode == "popular":
        if not (st.taste_model == "v2" and st.space is not None and c.sim is None):
            v += POPULAR_BOOST * build.popularity(c.track.rank)
    elif mode == "discover" and c.track.rank:
        v += DISCOVER_LONG_TAIL * (1.0 - build.popularity(c.track.rank))
    if liked and mode in ("normal", "popular"):
        v -= LIKED_DAMPING
    vec = vectors.get(c.key)
    if vec is not None:
        if st.taste_model == "v2":
            nearest = max((max(0.0, build._cos(vec, vectors.get(key))) for key in st.neg), default=0.0)
            v += SOUND_WEIGHT * (build._cos(vec, pos) - .5 * nearest)
        else:
            v += SOUND_WEIGHT * (build._cos(vec, pos) - build._cos(vec, neg))
    return v


def pick(st: State, p: Profile, mode: str, vectors: dict[str, list[float]], n: int = BATCH,
         queued: set[str] = frozenset(), first: candidates.Cand | None = None,
         values: dict[str, float] | None = None) -> list[candidates.Cand]:
    """The next `n`: best by `value` keeping the wave mode's familiar share, spacing all credited artists (including
    feats) by `ARTIST_GAP` / `FAMILIAR_ARTIST_GAP` / `SEED_ARTIST_GAP` plus skip cooldowns, throttling already-liked
    tracks in discovery-oriented modes, and never recycling heavily skipped familiar artists just to fill a quota."""
    pos = _weighted_center(st.positive_weights, vectors) if st.taste_model == "v2" else _center(st.pos, vectors)
    neg = None if st.taste_model == "v2" else _center(st.neg, vectors)
    pool = [c for c in [*(st.out[ref] for ref in st.out if ref in queued), *st.pool.values()]
            if c is not first and fp_of(c) not in st.heard and not _disliked(c, p)
            and (c.track.ref in queued or st.offered.isdisjoint(_recording_keys(c)))]
    ctx_neutral = _context_neutral(st) if st.context_psim else None
    cand_keys = {id(c): set(c.artist_keys) for c in pool}
    cand_liked = {id(c): _is_liked(c, p) for c in pool}
    vals = {id(c): value(c, st, vectors, pos, neg, c.track.ref in queued, ctx_neutral,
                         mode=mode, liked=cand_liked[id(c)])
            for c in pool}
    if values is not None:
        values.update((c.track.ref, vals[id(c)]) for c in pool)
    ranked = sorted(pool, key=lambda c: -vals[id(c)])
    share = WAVE_MODES.get(mode, WAVE_MODES["normal"])
    out: list[candidates.Cand] = [first] if first is not None else []
    if first is not None:
        keys = _recording_keys(first)
        ranked = [c for c in ranked if keys.isdisjoint(_recording_keys(c))]
    recent_artists = [set(played_artist_keys(x)) for x in st.played]
    recent_liked = [_played_is_liked(x, p) for x in st.played]

    def _fits_gap(c: candidates.Cand, seq_artists: list[set[str]], max_cap: int | None = None) -> bool:
        req = _required_gap(c, st)
        if max_cap is not None:
            req = min(req, max_cap)
        if req <= 1 or not seq_artists:
            return True
        keys = cand_keys[id(c)]
        return all(not (w & keys) for w in seq_artists[-(req - 1):])

    def _choose(eligible: list[candidates.Cand], want_fam: bool, liked_blocked: bool) -> candidates.Cand | None:
        if not eligible:
            return None
        if want_fam:
            fam_ok = [c for c in eligible if c.familiar and vals[id(c)] >= 0 and _artist_skips(c, st) < 2]
            if fam_ok:
                return next((c for c in fam_ok if not (liked_blocked and cand_liked[id(c)])), fam_ok[0])
            unfam_ok = [c for c in eligible if not c.familiar]
            return unfam_ok[0] if unfam_ok else eligible[0]
        unfam_ok = [c for c in eligible if not c.familiar]
        if unfam_ok:
            return unfam_ok[0]
        return next((c for c in eligible if not (liked_blocked and cand_liked[id(c)])), eligible[0])

    while len(out) < n and ranked:
        seq_artists = recent_artists + [cand_keys.get(id(c), set(c.artist_keys)) for c in out]
        seq_liked = recent_liked + [cand_liked.get(id(c), _is_liked(c, p)) for c in out]
        total, fam = st.started + len(out), st.started_familiar + sum(c.familiar for c in out)
        want_fam = share > 0 and (fam + 1 <= share * (total + 1) + 0.35)
        liked_blocked = mode in ("normal", "popular") and LIKED_GAP > 1 and any(seq_liked[-(LIKED_GAP - 1):])

        ok = [c for c in ranked if _fits_gap(c, seq_artists)]
        best = _choose(ok, want_fam, liked_blocked)
        if best is None:
            for cap in (6, 4, 2):
                best = _choose([c for c in ranked if _fits_gap(c, seq_artists, max_cap=cap)], want_fam, liked_blocked)
                if best is not None:
                    break
        if best is None:
            break
        keys = _recording_keys(best)
        ranked = [c for c in ranked if keys.isdisjoint(_recording_keys(c))]
        out.append(best)
    return out


def _disliked(c: candidates.Cand, p: Profile) -> bool:
    t = c.track
    return p.disliked(ref=t.ref if t.source in ("dz", "file") else None, nd_song_id=c.nd_song_id, artist=t.artist,
                      artist_ref=t.artist_ref, artists=t.artists, artist_refs=t.artist_refs)


async def reserve(s: AsyncSession, user: User, limit: int, exclude: set[str],
                  session_id: str | None = None) -> list[candidates.Cand]:
    """Preview the personal Wave's saved pool. Downloads leave its queue and history alone."""
    personal = select(WaveSession).where(
        WaveSession.user_id == user.id,
        or_(WaveSession.seed_json.is_(None), WaveSession.seed_json == JSON.NULL),
        WaveSession.cleared_at.is_(None),
        WaveSession.updated_at >= utcnow() - KEEP,
    )
    row = await s.scalar(personal.where(WaveSession.id == session_id)) if session_id else None
    if row is None:
        row = await s.scalar(personal.order_by(WaveSession.updated_at.desc(), WaveSession.id.desc()).limit(1))
    if row is None or not row.state_json:
        return []
    st = State.load(row.state_json)
    for pool in (st.pool, st.out):
        for ref, cand in list(pool.items()):
            if ref in exclude or not exclude.isdisjoint(_recording_keys(cand)):
                del pool[ref]
    if not st.pool and not st.out:
        return []
    profile = await build_profile(s, user, model="v2")
    return pick(st, profile, row.mode, {}, n=limit, queued=set(st.out))


async def _enqueue_previews(todo: list[candidates.Cand]) -> None:
    """Fetch preview URLs (Deezer with Apple/catalog fallback) and hand them to the embedder without stalling Wave."""
    try:
        urls = await asyncio.gather(*(build.preview_for_embed(c.track) for c in todo), return_exceptions=True)
        items = [{"key": c.key, "url": url} for c, url in zip(todo, urls, strict=True) if isinstance(url, str) and url]
        if items:
            async with embedder.EmbedderClient() as client:
                await client.embed(items)
    except embedder.EmbedderDown as e:
        log.debug("wave_picking: embedder unavailable for candidate embed: %r", e)
    except asyncio.CancelledError:
        raise
    except Exception as e:
        log.debug("wave_picking: background preview embed failed: %r", e)


async def warm_initial_vectors(rt: Runtime, *, top_n: int = INITIAL_EMBED_TOP,
                               timeout_s: float = INITIAL_EMBED_WAIT_S) -> int:
    """Briefly embed top unscored v2 candidates before the very first Wave hand-out."""
    st = rt.state
    p = rt.profile
    if st.taste_model != "v2" or not isinstance(p, V2Profile) or not embedder.configured() or timeout_s <= 0:
        return 0
    pool = list(st.pool.values())
    if not pool:
        return 0
    deadline = time.monotonic() + timeout_s
    try:
        async with asyncio.timeout(timeout_s):
            rt.vectors = await geometry_scores(p, pool, [*st.pos, *st.neg])
            st.space = {"model": p.geometry.model, "space_id": p.geometry.space_id,
                        "dim": p.geometry.dim} if p.geometry else None
            if not p.geometry:
                return 0
            for c in pool:
                c.score = build.score(c, weights(), p)
            todo = sorted(
                (c for c in pool if c.sim is None and not c.nd_song_id and c.track.source in build.PREVIEW_SOURCES),
                key=lambda c: -c.score,
            )[:top_n]
            if not todo:
                return sum(c.sim is not None for c in pool)
            now = time.monotonic()
            for c in todo:
                rt.asked[c.key] = now
            urls = await asyncio.gather(*(build.preview_for_embed(c.track) for c in todo), return_exceptions=True)
            items = [{"key": c.key, "url": url} for c, url in zip(todo, urls, strict=True)
                     if isinstance(url, str) and url]
            if not items:
                return sum(c.sim is not None for c in pool)
            async with embedder.EmbedderClient() as client:
                await client.embed(items)
            queued = {item["key"] for item in items}
            while time.monotonic() < deadline:
                sleep_s = min(INITIAL_EMBED_POLL_S, max(0.0, deadline - time.monotonic()))
                if sleep_s > 0:
                    await asyncio.sleep(sleep_s)
                rt.vectors = await geometry_scores(p, pool, [*st.pos, *st.neg])
                if all(c.sim is not None for c in todo if c.key in queued):
                    break
            return sum(c.sim is not None for c in pool)
    except (TimeoutError, embedder.EmbedderDown, OSError, ValueError) as e:
        log.debug("wave_picking: initial vector warmup skipped: %r", e)
        return 0


async def _vectors(rt: Runtime, queued: set[str] | None = None) -> dict[str, list[float]]:
    """Vectors of the best candidates and of the session's likes and skips (asked once, missing ones again a minute
    later)."""
    st = rt.state
    pending = st.out.values() if queued is None else (c for ref, c in st.out.items() if ref in queued)
    candidates = [*pending, *st.pool.values()]
    if st.context_keys and embedder.configured():
        now_m = time.monotonic()
        need_ctx = [
            c.key for c in candidates
            if c.key not in st.context_psim and rt.asked.get(f"ctx:{c.key}", -1e9) < now_m - ASK_AGAIN_S
        ]
        if need_ctx:
            ctx_scores, _, _ = await context_seed.context_similarity(st.context_keys, need_ctx, negative_keys=st.neg)
            st.context_psim.update(ctx_scores)
            for k in need_ctx:
                rt.asked[f"ctx:{k}"] = now_m
    if st.taste_model == "v2":
        p = rt.profile
        assert isinstance(p, V2Profile)
        rt.vectors = await geometry_scores(p, candidates, [*st.pos, *st.neg])
        st.space = {"model": p.geometry.model, "space_id": p.geometry.space_id,
                    "dim": p.geometry.dim} if p.geometry else None
        for c in candidates:
            c.score = build.score(c, weights(), p)
        if p.geometry:
            now = time.monotonic()
            todo = sorted(
                (c for c in candidates if c.sim is None and not c.nd_song_id
                 and c.track.source in build.PREVIEW_SOURCES
                 and rt.asked.get(c.key, 0) < now - ASK_AGAIN_S),
                key=lambda c: -c.score,
            )[:EMBED_NEW]
            if todo:
                for c in todo:
                    rt.asked[c.key] = now
                t = asyncio.create_task(_enqueue_previews(todo))
                rt.bg_tasks.add(t)
                t.add_done_callback(rt.bg_tasks.discard)
        return rt.vectors
    if not embedder.configured() or not (st.pos or st.neg):
        return rt.vectors
    best = sorted(candidates, key=lambda c: -c.score)[:VECTORS_TOP]
    now = time.monotonic()
    keys = [k for k in dict.fromkeys([*st.pos, *st.neg, *(c.key for c in best)])
            if k not in rt.vectors and rt.asked.get(k, 0) < now - ASK_AGAIN_S]
    if keys:
        try:
            async with embedder.EmbedderClient() as e:
                rt.vectors.update(await e.vectors(keys))
        except embedder.EmbedderDown as e:
            log.info("wave: no vectors: %s", e)
        for k in keys:
            rt.asked[k] = now
    return rt.vectors


def _match(st: State, ref: str | None, nd: str | None) -> tuple[str, candidates.Cand | Played] | None:
    """The handed out track an event names (by its ref or Navidrome song; `nd:<song>` refs too)."""
    if ref and ref.startswith("nd:"):
        ref, nd = None, nd or ref[3:]
    for c in st.out.values():
        if (ref and c.track.ref == ref) or (nd and c.nd_song_id == nd):
            return "out", c
    for x in reversed(st.played):
        if (ref and x.ref == ref) or (nd and x.nd_song_id == nd):
            return "played", x
    return None


def _start(st: State, c: candidates.Cand) -> Played:
    st.out.pop(c.track.ref, None)
    st.pool.pop(c.track.ref, None)
    x = _as_played(c)
    st.played = [*st.played, x][-HISTORY_MAX:]
    st.heard.add(fp_of(c))
    st.started += 1
    st.started_familiar += c.familiar
    return x


def _as_played(c: candidates.Cand) -> Played:
    return Played(ref=c.track.ref, nd_song_id=c.nd_song_id, key=c.key, artist=c.artist, familiar=c.familiar,
                  track=c.track.model_dump(mode="json"))


async def download_played(sid: str, rt: Runtime, x: Played) -> None:
    """A track played to its end that the library lacks: a quiet download (`query_json.wave`), unless one is under
    way already (the ♥ one, another session's)."""

    st = rt.state
    if not rt.download_finished or x.nd_song_id or not x.track or x.ref in st.downloads or not x.ref.startswith(("dz:", "sp:", "ym:")):
        return
    st.downloads.append(x.ref)
    t = CatalogTrack.model_validate(x.track)
    async with session_scope() as s:
        active = (await s.execute(select(DownloadItem.id).where(
            DownloadItem.status.in_(ACTIVE_STATUSES),
            DownloadItem.query_json["meta"]["track_ref"].as_string() == x.ref).limit(1))).scalar_one_or_none()
        if active is not None:
            return

        if await find_owned(s, artist=t.artist, title=t.title, duration_s=t.duration_s, isrc=t.isrc,
                            catalog_ref=t.ref) is not None:
            return
        row = await s.get(WaveSession, sid)
        if row is None:
            return
        if row.batch_id is None:
            batch = DownloadBatch(user_id=rt.user_id, origin="wave", title="Моя волна")
            s.add(batch)
            await s.flush()
            row.batch_id = batch.id
        item = DownloadItem(batch_id=row.batch_id, user_id=rt.user_id, query_json={
            "query": query_from_track(t).model_dump(),
            "meta": meta_from_catalog(t),
            "wave": {"session": sid}})
        s.add(item)
        await s.flush()
        await enqueue(s, "download_item", {"item_id": item.id})
    notify()
    log.info("wave %s: played to the end, downloading %s — %s", sid, t.artist, t.title)
