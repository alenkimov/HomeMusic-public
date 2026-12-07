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
import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app import auth, listen
from app.catalog import artist_page, lookup, track_records
from app.catalog.models import CatalogNotFound, CatalogTrack, numeric_id, split_ref
from app.catalog.registry import library_track as registered_track
from app.config import get_settings
from app.db import session_scope
from app.errors import EXTERNAL_ERRORS
from app.library.tracks import by_ref
from app.listen import ahead
from app.mixes import build, candidates, taste_select, wave_pool, wave_sources
from app.mixes.core import settings_of
from app.mixes.resolve import library_track
from app.mixes.taste import TasteTrack, artist_key
from app.mixes.taste_build import build_profile
from app.mixes.taste_math import V2Profile
from app.mixes.taste_select import prepare
from app.mixes.taste_select import seeds as select_seeds
from app.mixes.wave_events import learn, record
from app.mixes.wave_picking import _disliked, _session_weights, _vectors, pick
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
)
from app.models.accounts import User
from app.models.artists import TrackArtist
from app.models.base import utcnow
from app.models.library import Track, TrackFile
from app.models.mixes import WaveItem, WaveSession
from app.models.plays import PlayEvent
from app.services import svc

log = logging.getLogger(__name__)


def title_of(seed: dict[str, Any] | None) -> str:
    if not seed:
        return "Моя волна"
    return f"Волна по треку «{seed.get('title')}»" if seed.get("ref") else f"Волна: {seed.get('artist')}"


@dataclass
class Batch:
    session_id: str
    title: str
    mode: str
    seed: dict[str, Any] | None
    tracks: list[candidates.Cand]
    pending: bool  # sources still answering in the background
    recorded: Any = None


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
        elif ref.startswith(("dz:", "sp:", "ym:")):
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
        if lt.source == "dz" and (full := await track_records.catalog_track(lt.ref)) is not None:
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
        if not ref.startswith(("dz:", "sp:", "ym:")) or (t := await track_records.catalog_track(ref)) is None:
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
                        TrackArtist.artist_id == a.hub_artist_id, Track.path.is_not(None),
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
    now = now or utcnow()
    rows = list((await s.execute(select(WaveSession).where(WaveSession.updated_at < now - KEEP,
                                                           WaveSession.cleared_at.is_(None)))).scalars())
    for row in rows:
        old = row.state_json or {}
        row.state_json = {"cleared": True, **{k: old[k] for k in CLEARED_KEYS if k in old}}
        row.cleared_at = now
        if (rt := _rt.pop(row.id, None)) is not None:
            for t in rt.tasks:
                t.cancel()
    return len(rows)


async def start(user: User, seed: dict[str, Any] | None, mode: str | None, *, origin: str | None = None,
                client: str | None = None, restart_of: str | None = None,
                request: dict[str, Any] | None = None) -> Batch:
    """A new session. `origin`, `client`, `restart_of` and `request` (the start's body as it came) are kept for the
    analytics only."""

    cfg = get_settings().cfg.mixes
    async with session_scope() as s:
        await clear_old(s)
        mode = mode or (await settings_of(s, user.id)).mode
    seed_track, seed_artist = await _seed(seed, user) if seed else (None, None)
    async with session_scope() as s:
        profile = await build_profile(s, user, model=cfg.taste_model)
    if isinstance(profile, V2Profile):
        await prepare(profile)
    seeds: list[TasteTrack] = []
    if seed_track is None and seed_artist is None:
        if isinstance(profile, V2Profile):
            seeds = await select_seeds(profile, cfg.seeds)
        else:
            seeds = profile.seeds(cfg.seeds) or await taste_select.cold_seeds(profile, cfg.seeds)
        if profile.empty or not seeds:
            raise WaveError(409, "Волне не от чего оттолкнуться: послушайте что-нибудь или выберите исполнителей")
    sid = uuid.uuid4().hex[:16]
    rt = Runtime(user_id=user.id, mode=mode, state=State(taste_model=cfg.taste_model), profile=profile)
    rt.state.seeds_used = [t.key for t in seeds]
    rt.state.seed_artist = artist_key(seed_artist["name"]) if seed_artist else None
    seed_json = ({"ref": seed_track.ref, "artist": seed_track.artist, "title": seed_track.title} if seed_track
                 else {k: v for k, v in (("artist_ref", seed_artist.get("ref")), ("artist", seed_artist["name"]),
                                         ("nd_artist_id", seed_artist.get("nd_artist_id"))) if v}
                 if seed_artist else None)
    async with session_scope() as s:
        s.add(WaveSession(id=sid, user_id=user.id, mode=mode, seed_json=seed_json, state_json={}, origin=origin,
                          client=client, restart_of=restart_of, taste_model=cfg.taste_model, request_json=request))
    _rt[sid] = rt
    async with rt.lock:
        first = None
        if seed_track is not None:
            first = candidates.Cand(track=seed_track, gens={"seed": 0})
            await build.link_library({seed_track.ref: first})
            if _disliked(first, profile):
                first = None
            else:
                first.familiar = build.keep(first, profile, cfg) and first.familiar
                first.score = build.score(first, weights(), profile)
        if first is not None:
            rt.state.heard.add(fp_of(first))  # the radios' copies of the seed stay out
        await wave_pool.gather(sid, rt, list(wave_sources.generators(profile, seed_track, seed_artist, seeds).items()),
                      lambda: len(rt.state.pool) >= 4 * BATCH)
        tracks = await _hand_out(sid, rt, set(), first)
        pending = bool(rt.tasks)
    return Batch(sid, title_of(seed_json), mode, seed_json, tracks, pending)


async def next_batch(user: User, sid: str, played: list[Any], queued: list[str]) -> Batch:
    rt = await _runtime(sid, user)
    if not rt.state.pool and rt.tasks:  # nothing to pick from yet: the sources still answer (outside the lock)
        await asyncio.wait(set(rt.tasks), timeout=get_settings().wave_wait_s)
    async with rt.lock:
        async with session_scope() as s:
            recorded, events = await record(s, sid, user.id, played)
            if rt.state.taste_model == "v2":
                events = list((await s.execute(select(PlayEvent).where(PlayEvent.user_id == user.id,
                    PlayEvent.context == f"wave:{sid}", PlayEvent.ts <= utcnow())
                    .order_by(PlayEvent.ts, PlayEvent.id))).scalars())
            row = await s.get(WaveSession, sid)
            seed_json = row.seed_json if row else None
            if row is not None:
                row.next_calls = (row.next_calls or 0) + 1
        await _profile(rt, user)  # Must follow the event transaction, including external state changes.
        await learn(sid, rt, events)
        st = rt.state
        if len(st.pool) < POOL_LOW:
            _refill(sid, rt)
        tracks = await _hand_out(sid, rt, {q for q in queued if q in st.out})
        pending = bool(rt.tasks)
    return Batch(sid, title_of(seed_json), rt.mode, seed_json, tracks, pending, recorded)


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
        _session_weights(st, rt.profile)
    values: dict[str, float] = {}
    tracks = pick(st, rt.profile, rt.mode, await _vectors(rt, queued), queued=queued, first=first, values=values)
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
    for rt in _rt.values():
        for t in rt.tasks:
            t.cancel()
    _rt.clear()


def generator_title(name: str) -> str:
    return TITLES.get(name) or build.GENERATOR_TITLES.get(name, name)


def top_generator(c: candidates.Cand) -> str:
    w = weights()
    return max(c.gens, key=lambda g: w.get(g, 0.5) / math.log2(c.gens[g] + 2)) if c.gens else "seed"
