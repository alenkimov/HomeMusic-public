"""«Открытия недели» v2: once a week, `SIZE` tracks of artists the user has never heard.

Candidate retrieval drops `deezer_radio` in favor of Spotify playlist co-occurrence (`playlist_cooccurrence`),
a 2-hop artist neighborhood walk (`scene_2hop`), YouTube Music radio, Yandex similar tracks, Last.fm similar,
and ListenBrainz Weekly Exploration. What is let through:

- strictly personal novelty: tracks from any streaming catalog (`sp`, `am`, `ym`, `mb`, `dz`) are eligible;
  only tracks and artists that *this* user owns, saved, liked, heard >= 30s, or saw in an earlier issue are excluded;
- anti-slop shield: piano/acoustic/8-bit covers, soundtrack cover farms, lullabies, karaoke, and relaxation dumps
  are rejected without penalizing instrumental electronic / breakcore artists;
- bell-curve popularity calibration: emerging/scene artists (`5k–450k` listeners) score highest, stadium mainstream
  (`> 3.5M`) and tiny stray uploads (`< 500` listeners and `< 2k` plays) are rejected;
- one track per artist and proportional quotas across 3–5 taste clusters (functional/OST seeds isolated when
  at least 3 music seeds exist).

Issues are kept (`discovery_issues`); the week's issue is built on Monday morning, or on the first look if there is none.
"""

from __future__ import annotations

import asyncio
import logging
import math
import time
from datetime import date, datetime, timedelta
from types import SimpleNamespace

from sqlalchemy import or_, select
from sqlalchemy.exc import SQLAlchemyError

from app import favorites, integrations, listenbrainz
from app.catalog.models import CatalogNotFound, CatalogTrack, split_ref
from app.config import get_settings
from app.db import session_scope
from app.errors import EXTERNAL_ERRORS
from app.events import bus
from app.jobs.queue import enqueue, handler, notify
from app.library.owned import annotate_tracks
from app.matching.normalize import fingerprint
from app.mixes import build as builder
from app.mixes.build_order import _take
from app.mixes.candidates import Cand
from app.mixes.core import PRIORITY_MIX, WEEKLY, save_weekly
from app.mixes.discover_sources import (
    DISCOVER_WEIGHTS,
    LISTENBRAINZ_GEN,
    MAX_LISTENERS,
    MIN_LISTENERS,
    PLAYLIST_COOCCURRENCE_GEN,
    POP_CAL_WEIGHT,
    SCENE_2HOP_GEN,
    DiscoveryContext,
    DiscoveryOff,
    calibrated_popularity,
    fetch_playlist_cooccurrence,
    fetch_scene_2hop,
    is_functional_playlist_name,
    popularity_reject_reason,
    resolve_sp_artist_ids,
    select_discover_clusters,
    select_with_quotas,
    slop_reason,
)
from app.mixes.resolve import resolve_hits
from app.mixes.taste import Profile, artist_key
from app.mixes.taste_build import build_profile
from app.mixes.taste_math import V2Profile
from app.mixes.taste_select import prepare
from app.models.accounts import User
from app.models.base import utcnow
from app.models.library import Track, TrackFile
from app.models.mixes import DiscoveryIssue, Mix
from app.models.playlists import Playlist, PlaylistItem
from app.models.plays import ListenHistory, PlayEvent
from app.models.system import Job
from app.services import svc

log = logging.getLogger(__name__)

SIZE = 30
MAX_FANS = MAX_LISTENERS
MIN_FANS = MIN_LISTENERS
FAN_CHECK = 200
FAN_LOOKUP_PARALLEL = 6
MAX_FAN_LOOKUPS = 64
FAN_BATCH_TIMEOUT_S = 14.0
SINGLE_GEN_POOL_CAP = 0.70
SEEDS = 16
BUILD_HOUR = 5  # Monday, local time
GENS = ("ytm_radio", "lastfm_similar", "yandex_similar")
LISTENBRAINZ = LISTENBRAINZ_GEN
WEIGHTS = dict(DISCOVER_WEIGHTS)
JOB = "discover_build"
CHECK_EVERY_S = 1800


def week_of(local: datetime) -> date:
    """The Monday of the issue that is current at this local time (before Monday's hour — last week's)."""
    day = local.date() - timedelta(days=local.weekday())
    return day - timedelta(days=7) if local.weekday() == 0 and local.hour < BUILD_HOUR else day


async def fans_of(artist_ref: str | None) -> int | None:
    """Audience size for an artist from Spotify (`sp:`), Yandex (`ym:`), or Deezer (`dz:`)."""
    if not artist_ref:
        return None
    src, id_ = split_ref(artist_ref)
    try:
        if src == "sp" and svc.spotify is not None:
            artist = (await svc.spotify.artist_page(id_)).artist
            return artist.monthly_listeners if artist.monthly_listeners is not None else artist.nb_fans
        if src == "ym" and svc.yandex is not None:
            listeners = await svc.yandex.listeners(id_)
            return listeners if listeners is not None else (await svc.yandex.get_artist(id_)).artist.nb_fans
        if src == "dz" and svc.deezer is not None:
            return (await svc.deezer.get_artist(id_)).nb_fans
    except (CatalogNotFound, *EXTERNAL_ERRORS, RuntimeError, ValueError, KeyError, TypeError) as e:
        log.info("discover: artist %s not read: %r", artist_ref, e)
    return None


async def _fans_by_name(artist_name: str) -> int | None:
    """Audience fallback by exact normalized name when `artist_ref` has no listener count (`am:`/`mb:`/`None`)."""
    target = artist_key(artist_name)
    if not target:
        return None
    try:
        if svc.spotify is not None:
            res = await svc.spotify.search(artist_name, kinds=("artist",), limit=3)
            for hit in res.artists:
                if artist_key(hit.name) == target:
                    return await fans_of(hit.ref)
        if svc.yandex is not None:
            res = await svc.yandex.search(artist_name)
            for hit in res.artists[:3]:
                if artist_key(hit.name) == target:
                    return await fans_of(hit.ref)
    except (CatalogNotFound, *EXTERNAL_ERRORS, RuntimeError, ValueError, KeyError, TypeError) as e:
        log.info("discover: artist name %s not read: %r", artist_name, e)
    return None


def _dominant_gen(c: Cand, weights: dict[str, float]) -> str:
    if not c.gens:
        return "unknown"
    return max(c.gens, key=lambda g: weights.get(g, 0.5) / math.log2(c.gens[g] + 2))


def _balanced_pool(kept: list[Cand], limit: int, weights: dict[str, float]) -> list[Cand]:
    """Take top `limit` candidates while capping any single generator at 70% when alternatives exist."""
    if len(kept) <= limit:
        return list(kept)
    per_gen_cap = max(1, int(limit * SINGLE_GEN_POOL_CAP))
    counts: dict[str, int] = {}
    primary: list[Cand] = []
    deferred: list[Cand] = []
    for c in kept:
        dom = _dominant_gen(c, weights)
        if counts.get(dom, 0) < per_gen_cap and len(primary) < limit:
            primary.append(c)
            counts[dom] = counts.get(dom, 0) + 1
        else:
            deferred.append(c)
    if len(primary) < limit:
        primary.extend(deferred[: limit - len(primary)])
    return primary


def _fan_key(track: CatalogTrack) -> str:
    return track.artist_ref or f"name:{artist_key(track.artist)}"


async def _bounded_fan_lookups(pool: list[Cand], context: DiscoveryContext | None) -> dict[str, int | None]:
    sem = asyncio.Semaphore(FAN_LOOKUP_PARALLEL)
    todo: dict[str, tuple[str | None, str]] = {}
    for c in pool:
        if len(todo) >= MAX_FAN_LOOKUPS:
            break
        if context is not None and context.metrics_for(c.track).listeners is not None:
            continue
        key = _fan_key(c.track)
        if key == "name:" or key in todo:
            continue
        todo[key] = (c.track.artist_ref, c.track.artist)
    if not todo:
        return {}

    async def lookup_one(key: str, ref: str | None, name: str) -> tuple[str, int | None]:
        async with sem:
            if ref:
                got = await fans_of(ref)
                if got is not None or split_ref(ref)[0] in ("sp", "ym", "dz"):
                    return key, got
            return key, await _fans_by_name(name)

    tasks = [asyncio.create_task(lookup_one(k, ref, name)) for k, (ref, name) in todo.items()]
    done, pending = await asyncio.wait(tasks, timeout=FAN_BATCH_TIMEOUT_S)
    for task in pending:
        task.cancel()
    if pending:
        await asyncio.gather(*pending, return_exceptions=True)
    out: dict[str, int | None] = {}
    for task in done:
        if not task.cancelled() and task.exception() is None:
            k, val = task.result()
            out[k] = val
    return out


def novel(
    c: Cand,
    p: Profile,
    known_artists: set[str],
    past: set[str],
    *,
    owned_tracks: set[str] | None = None,
) -> str | None:
    """Why a candidate is not a discovery for this user (none: it is one)."""
    t = c.track
    if t.source == "nd":
        return "library"
    fp = fingerprint(t.artist, t.title)
    if owned_tracks is None:
        if c.nd_song_id:
            return "library"
    elif t.ref in owned_tracks or fp in owned_tracks or (c.nd_song_id and f"nd:{c.nd_song_id}" in owned_tracks):
        return "library"
    if p.disliked(ref=t.ref, nd_song_id=None, artist=t.artist, artist_ref=t.artist_ref, artists=t.artists,
                  artist_refs=t.artist_refs):
        return "disliked"
    if p.find(ref=t.ref, nd_song_id=None, fp=fp) is not None:
        return "heard"
    if t.ref in past or fp in past:
        return "earlier_issue"
    names = {artist_key(a) for a in [t.artist, *(t.artists or [])] if a}
    if names & known_artists or any(a in p.artists or p.artist_listens.get(a, 0) > 0 for a in names):
        return "known_artist"
    return None


async def pick(
    p: Profile,
    cands: list[Cand],
    *,
    known_artists: set[str],
    past: set[str],
    stats: dict[str, object],
    owned_tracks: set[str] | None = None,
    context: DiscoveryContext | None = None,
) -> list[Cand]:
    """Filter, score with bell-curve popularity and v2 sound, select by cluster quotas, and order."""
    cfg = get_settings().cfg.mixes
    weights = {**cfg.weights, **WEIGHTS}
    rejected: dict[str, int] = {}
    kept: list[Cand] = []
    for c in cands:
        reason = (
            builder.keep_reason(c, p, cfg)
            or slop_reason(c.track)
            or novel(c, p, known_artists, past, owned_tracks=owned_tracks)
        )
        if reason is None:
            kept.append(c)
        else:
            rejected[reason] = rejected.get(reason, 0) + 1
    for c in kept:
        c.familiar = False
        base_gen = float(builder.score_parts(c, weights, p)["generators"] or 0.0)
        if context is not None:
            fp = fingerprint(c.track.artist, c.track.title)
            aff = context.playlist_affinity.get(c.track.ref) or context.playlist_affinity.get(fp) or 0.0
            co_n = context.playlist_co.get(c.track.ref) or context.playlist_co.get(fp) or 0
            if aff > 0 or co_n > 1:
                base_gen += min(0.85, 0.5 * aff + 0.25 * max(0, co_n - 1))
        c.score = base_gen
    kept.sort(key=lambda c: -c.score)
    pool = _balanced_pool(kept, FAN_CHECK, weights)
    vectors = await builder.sound(p, pool, stats)
    fetched_fans = await _bounded_fan_lookups(pool, context)
    out: list[Cand] = []
    listeners_by_key: dict[str, int | None] = {}
    for c in pool:
        fkey = _fan_key(c.track)
        m = context.metrics_for(c.track) if context is not None else None
        listeners = fetched_fans[fkey] if fkey in fetched_fans else (m.listeners if m else None)
        plays = m.plays if (m and m.plays is not None) else c.track.spotify_plays
        listeners_by_key[fkey] = listeners
        if (pop_rej := popularity_reject_reason(listeners, plays)) is not None:
            rejected[pop_rej] = rejected.get(pop_rej, 0) + 1
            continue
        if isinstance(p, V2Profile):
            if c.sim is not None:
                sound_term = builder.SIM_WEIGHT * p.maturity * c.sim
            elif p.geometry is not None:
                sound_term = builder.SIM_WEIGHT * p.maturity * builder.UNSCORED_SIM_PENALTY
            else:
                sound_term = 0.0
            maturity: float | None = p.maturity
        else:
            sound_term = builder.SIM_WEIGHT * (c.sim or 0.0)
            maturity = None
        gens_term = c.score
        pop_term = POP_CAL_WEIGHT * calibrated_popularity(listeners, plays)
        c.score = gens_term + sound_term + pop_term
        c.parts = {
            "generators": gens_term,
            "sound": sound_term,
            "popularity": pop_term,
            "track_penalty": 0,
            "artist_penalty": 0,
            "maturity": maturity,
            "total": c.score,
        }
        out.append(c)
    out.sort(key=lambda c: -c.score)
    stats["rejected"], stats["kept"], stats["candidates"] = rejected, len(out), len(cands)
    if context is not None and context.clusters:
        selected = select_with_quotas(out, SIZE, context.clusters, context.cand_clusters, max_per_artist=1)
        cluster_used: dict[str, int] = {}
        for c in selected:
            cid = context.cluster_for(c.track) or "overflow"
            cluster_used[cid] = cluster_used.get(cid, 0) + 1
        stats["clusters"] = {
            "quotas": {cl.cluster_id: cl.quota for cl in context.clusters},
            "used": cluster_used,
        }
    else:
        selected = _take(out, SIZE, {}, 1)
    picked = builder.order(selected, vectors)
    stats["fans"] = [listeners_by_key.get(_fan_key(c.track)) for c in picked]
    return picked


async def listenbrainz_tracks(user_id: int) -> list[CatalogTrack]:
    async with session_scope() as s:
        if await integrations.latest_owned(s, user_id, "listenbrainz") is None:
            raise builder.Off("ListenBrainz не подключён")
    hits = await listenbrainz.weekly_exploration(user_id)
    return [t for t in await resolve_hits(LISTENBRAINZ, hits) if t is not None]


def _record_owned(
    artists: set[str],
    owned: set[str],
    *,
    artist: str | None = None,
    title: str | None = None,
    ref: str | None = None,
    nd_song_id: str | None = None,
) -> None:
    if artist and (ak := artist_key(artist)):
        artists.add(ak)
    if ref:
        owned.add(ref)
    if nd_song_id:
        owned.add(f"nd:{nd_song_id}")
    if artist and title and (fp := fingerprint(artist, title)):
        owned.add(fp)


async def user_library_footprint(user_id: int) -> tuple[set[str], set[str]]:
    """Return `(known_artists, owned_tracks)` strictly personal to `user_id`."""
    artists: set[str] = set()
    owned: set[str] = set()
    async with session_scope() as s:
        playlist_rows = (
            await s.execute(
                select(Track.artist, Track.title, Track.ref, TrackFile.nd_song_id)
                .join(PlaylistItem, PlaylistItem.track_id == Track.id)
                .join(Playlist, Playlist.id == PlaylistItem.playlist_id)
                .outerjoin(TrackFile, (TrackFile.track_id == Track.id) & TrackFile.main.is_(True))
                .where(Playlist.user_id == user_id)
            )
        ).all()
        for artist, title, ref, nd_id in playlist_rows:
            _record_owned(artists, owned, artist=artist, title=title, ref=ref, nd_song_id=nd_id)

        favs = await favorites.snapshot(s, user_id, only="track")
        lookup_refs: set[str] = set()
        lookup_nds: set[str] = set()
        for st in favs.values():
            if not st.liked:
                continue
            data = st.data or {}
            artist = data.get("artist") if isinstance(data.get("artist"), str) else None
            title = data.get("title") if isinstance(data.get("title"), str) else None
            _record_owned(artists, owned, artist=artist, title=title, ref=st.ref, nd_song_id=st.nd_id)
            if not artist:
                if st.ref:
                    lookup_refs.add(st.ref)
                if st.nd_id:
                    lookup_nds.add(st.nd_id)
        if lookup_refs or lookup_nds:
            conds = []
            if lookup_refs:
                conds.append(Track.ref.in_(list(lookup_refs)))
            if lookup_nds:
                conds.append(Track.id.in_(select(TrackFile.track_id).where(TrackFile.nd_song_id.in_(list(lookup_nds)))))
            for artist, title, ref, nd_id in (
                await s.execute(
                    select(Track.artist, Track.title, Track.ref, TrackFile.nd_song_id)
                    .outerjoin(TrackFile, (TrackFile.track_id == Track.id) & TrackFile.main.is_(True))
                    .where(or_(*conds))
                )
            ).all():
                _record_owned(artists, owned, artist=artist, title=title, ref=ref, nd_song_id=nd_id)

        play_rows = (
            await s.execute(
                select(Track.artist, Track.title, Track.ref, TrackFile.nd_song_id,
                       PlayEvent.ref, PlayEvent.nd_song_id, PlayEvent.track_metadata)
                .outerjoin(Track, Track.id == PlayEvent.track_id)
                .outerjoin(TrackFile, (TrackFile.track_id == Track.id) & TrackFile.main.is_(True))
                .where(
                    PlayEvent.user_id == user_id,
                    or_(
                        PlayEvent.listened_ms >= 30_000,
                        PlayEvent.listened_ms.is_(None) & (PlayEvent.position_s >= 30.0),
                        PlayEvent.listened_ms.is_(None) & (PlayEvent.kind == "finish"),
                    ),
                )
            )
        ).all()
        for t_artist, t_title, t_ref, t_nd, e_ref, e_nd, meta in play_rows:
            meta_dict = meta if isinstance(meta, dict) else {}
            m_artist = meta_dict.get("artist") if isinstance(meta_dict.get("artist"), str) else None
            m_title = meta_dict.get("title") if isinstance(meta_dict.get("title"), str) else None
            _record_owned(
                artists, owned,
                artist=t_artist or m_artist,
                title=t_title or m_title,
                ref=t_ref or e_ref,
                nd_song_id=t_nd or e_nd,
            )

        history_rows = (
            await s.execute(
                select(ListenHistory.artist, ListenHistory.title, ListenHistory.spotify_id)
                .where(ListenHistory.user_id == user_id, ListenHistory.ms >= 30_000)
                .distinct()
            )
        ).all()
        for artist, title, sp_id in history_rows:
            _record_owned(artists, owned, artist=artist, title=title, ref=f"sp:{sp_id}" if sp_id else None)

        created_rows = (
            await s.execute(
                select(Track.artist, Track.title, Track.ref, TrackFile.nd_song_id)
                .outerjoin(TrackFile, (TrackFile.track_id == Track.id) & TrackFile.main.is_(True))
                .where(Track.created_by == user_id)
            )
        ).all()
        for artist, title, ref, nd_id in created_rows:
            _record_owned(artists, owned, artist=artist, title=title, ref=ref, nd_song_id=nd_id)

    return artists, owned


async def known_artists_of(user_id: int) -> set[str]:
    """Artists belonging to `user_id` (playlists, likes, >=30s listens, history, created tracks)."""
    artists, _ = await user_library_footprint(user_id)
    return artists


async def functional_seed_keys(user_id: int) -> tuple[frozenset[str], frozenset[str]]:
    """Collect track and artist keys from the user's functional/OST/sleep playlists."""
    tracks: set[str] = set()
    artists: set[str] = set()
    async with session_scope() as s:
        pls = (await s.execute(select(Playlist.id, Playlist.name).where(Playlist.user_id == user_id))).all()
        func_ids = [pid for pid, name in pls if is_functional_playlist_name(name)]
        if not func_ids:
            return frozenset(), frozenset()
        rows = (
            await s.execute(
                select(Track.artist, Track.title, Track.ref, TrackFile.nd_song_id)
                .join(PlaylistItem, PlaylistItem.track_id == Track.id)
                .outerjoin(TrackFile, (TrackFile.track_id == Track.id) & TrackFile.main.is_(True))
                .where(PlaylistItem.playlist_id.in_(func_ids))
            )
        ).all()
    for artist, title, ref, nd_id in rows:
        _record_owned(artists, tracks, artist=artist, title=title, ref=ref, nd_song_id=nd_id)
    return frozenset(tracks), frozenset(artists)


async def past_of(user_id: int, but: date | None = None) -> set[str]:
    """Refs and names of the tracks of the user's other issues."""
    out: set[str] = set()
    async with session_scope() as s:
        rows = (await s.execute(select(DiscoveryIssue).where(DiscoveryIssue.user_id == user_id))).scalars()
        for issue in rows:
            if issue.week == but:
                continue
            for t in issue.tracks_json or []:
                out.add(str(t.get("ref")))
                out.add(fingerprint(t.get("artist") or "", t.get("title") or ""))
    return out


async def build_for(user_id: int, now: datetime | None = None) -> DiscoveryIssue | None:
    """Builds this week's issue (in place of the one this week has, if any). None: nothing to go by yet."""
    cfg = get_settings().cfg.mixes
    t0 = time.monotonic()
    week = week_of(builder.local_now(now))
    async with session_scope() as s:
        user = await s.get(User, user_id)
        if user is None:
            return None
        p = await build_profile(s, user, model="v2")
    if p.empty:
        log.info("discover: user %s has no history yet", user_id)
        return None
    known_artists, owned_tracks = await user_library_footprint(user_id)
    func_tracks, func_artists = await functional_seed_keys(user_id)
    if isinstance(p, V2Profile):
        await prepare(p)
    clusters = await select_discover_clusters(
        p, SEEDS, SIZE, functional_tracks=func_tracks, functional_artists=func_artists
    )
    seeds = list({t.key: t for cl in clusters for t in cl.seeds}.values())
    ctx = DiscoveryContext(
        clusters=clusters,
        seed_to_cluster={ak: cl.cluster_id for cl in clusters for ak in cl.artist_keys},
    )
    sp_ids = await resolve_sp_artist_ids(seeds)
    stats: dict[str, object] = {
        "seeds": [f"{t.artist} — {t.title}" for t in seeds],
        "taste_model": "v2" if isinstance(p, V2Profile) else "v1",
    }

    async def playlist_co() -> list[CatalogTrack]:
        try:
            return await fetch_playlist_cooccurrence(p, clusters, known_artists, sp_ids, ctx)
        except DiscoveryOff as e:
            raise builder.Off(str(e)) from e

    async def scene_2hop() -> list[CatalogTrack]:
        try:
            return await fetch_scene_2hop(p, clusters, known_artists, sp_ids, ctx)
        except DiscoveryOff as e:
            raise builder.Off(str(e)) from e

    gens = {k: v for k, v in builder.generators(p, seeds[:8]).items() if k in GENS}
    gens[LISTENBRAINZ] = lambda: listenbrainz_tracks(user_id)
    gens[PLAYLIST_COOCCURRENCE_GEN] = playlist_co
    gens[SCENE_2HOP_GEN] = scene_2hop
    results = await builder.run_generators(gens)
    cands = builder.merge(results)
    await builder.link_library(cands)
    picked = await pick(
        p,
        list(cands.values()),
        known_artists=known_artists,
        past=await past_of(user_id, but=week),
        stats=stats,
        owned_tracks=owned_tracks,
        context=ctx,
    )
    all_weights = {**cfg.weights, **WEIGHTS}
    used: dict[str, int] = {}
    for c in picked:
        dom = _dominant_gen(c, all_weights)
        used[dom] = used.get(dom, 0) + 1
    stats["generators"] = {r.name: {"tracks": len(r.tracks), "used": used.get(r.name, 0), "seconds": r.seconds,
                                    **({"error": r.error} if r.error else {}), **({"off": True} if r.off else {})}
                           for r in results}
    stats["build_seconds"] = round(time.monotonic() - t0, 1)
    if not picked:
        log.info("discover: nothing new found for user %s: %s", user_id, stats.get("rejected"))
        return None
    tracks = [c.track.model_dump(mode="json") for c in picked]
    async with session_scope() as s:
        issue = (await s.execute(select(DiscoveryIssue).where(
            DiscoveryIssue.user_id == user_id, DiscoveryIssue.week == week))).scalar_one_or_none()
        if issue is None:
            issue = DiscoveryIssue(user_id=user_id, week=week)
            s.add(issue)
        issue.tracks_json, issue.stats_json, issue.created_at = tracks, stats, utcnow()
        await s.flush()
        issue_id = issue.id
    # the issue's tracks are downloaded and kept as a playlist, the way «Микс дня» is (`app/for_you.py`)
    try:
        await save_weekly(user_id, picked, issue_id=issue_id, description=f"Неделя с {week:%d.%m.%Y}")
    except (SQLAlchemyError, *EXTERNAL_ERRORS):
        log.exception("discover: the issue of user %s was not made a playlist", user_id)
    bus.publish(user_id, "library", {"kind": "discoveries", "issue_id": issue.id})
    log.info("discover: issue of %s for user %s: %s tracks in %s s", week, user_id, len(tracks), stats["build_seconds"])
    return issue


@handler(JOB)
async def handle_build(job: Job) -> None:
    await build_for(int(job.payload_json["user_id"]))


async def building(s, user_id: int) -> bool:
    return (await s.execute(select(Job.id).where(
        Job.kind == JOB, Job.status.in_(("queued", "running")),
        Job.payload_json["user_id"].as_integer() == user_id).limit(1))).scalar_one_or_none() is not None


async def enqueue_build(s, user_id: int) -> bool:
    if await building(s, user_id):
        return False

    await enqueue(s, JOB, {"user_id": user_id}, priority=PRIORITY_MIX, max_attempts=2)
    return True


async def due_users(now: datetime | None = None) -> list[int]:
    """Users who have no issue of the current week yet."""
    week = week_of(builder.local_now(now))
    out: list[int] = []
    async with session_scope() as s:
        have = set((await s.execute(select(DiscoveryIssue.user_id).where(DiscoveryIssue.week == week))).scalars())
        for user_id in (await s.execute(select(User.id).order_by(User.id))).scalars():
            if user_id not in have and await enqueue_build(s, user_id):
                out.append(user_id)
    if out:
        notify()
    return out


# a user whose build found nothing is not asked about again every half an hour: once a day is enough
_tried: dict[int, date] = {}


async def ensure_playlist(user_id: int) -> bool:
    """The user's latest issue is kept as a mix of the week (`core.save_weekly`) — made here for an issue built before
    issues were kept so, or whose keeping failed. True: it was made now."""
    async with session_scope() as s:
        issue = (await s.execute(select(DiscoveryIssue).where(DiscoveryIssue.user_id == user_id)
                                 .order_by(DiscoveryIssue.week.desc()).limit(1))).scalar_one_or_none()
        if issue is None or not issue.tracks_json:
            return False
        kept = [m for m in (await s.execute(select(Mix).where(
            Mix.user_id == user_id, Mix.kind == WEEKLY, Mix.status == "active"))).scalars()
            if (m.stats_json or {}).get("issue") == issue.id]
        if kept:
            return False
        issue_id, week = issue.id, issue.week
        found = await annotate_tracks(s, as_tracks(issue), user_id)
    picked = [SimpleNamespace(track=CatalogTrack.model_validate(t.model_dump()), nd_song_id=t.nd_song_id,
                              library_track_id=t.library_track_id, generator="discover", score=0.0,
                              features=lambda t=t: {"track": CatalogTrack.model_validate(t.model_dump()).model_dump(mode="json")})
              for t in found]
    await save_weekly(user_id, picked, issue_id=issue_id, description=f"Неделя с {week:%d.%m.%Y}")
    return True


async def loop() -> None:
    await asyncio.sleep(420)
    while True:
        try:
            today = builder.local_now().date()
            users = [u for u in await _due_untried(today)]
            if users:
                log.info("discoveries queued for users %s", users)
            await _keep_issues()
        except (SQLAlchemyError, *EXTERNAL_ERRORS, OSError, RuntimeError, ValueError):
            log.exception("discoveries schedule failed")
        await asyncio.sleep(CHECK_EVERY_S)


async def _keep_issues() -> None:
    """Every user's latest issue kept as a mix of the week (`ensure_playlist`): one built before issues were kept as
    playlists, or whose keeping failed."""
    async with session_scope() as s:
        users = list((await s.execute(select(User.id).order_by(User.id))).scalars())
    for user_id in users:
        try:
            await ensure_playlist(user_id)
        except (SQLAlchemyError, *EXTERNAL_ERRORS):
            log.exception("discoveries: the issue of user %s was not made a playlist", user_id)


async def _due_untried(today: date) -> list[int]:
    week = week_of(builder.local_now())
    out: list[int] = []
    async with session_scope() as s:
        have = set((await s.execute(select(DiscoveryIssue.user_id).where(DiscoveryIssue.week == week))).scalars())
        for user_id in (await s.execute(select(User.id).order_by(User.id))).scalars():
            if user_id in have or _tried.get(user_id) == today:
                continue
            _tried[user_id] = today
            if await enqueue_build(s, user_id):
                out.append(user_id)
    if out:
        notify()
    return out


def as_tracks(issue: DiscoveryIssue) -> list[CatalogTrack]:
    return [CatalogTrack(**t) for t in issue.tracks_json or []]
