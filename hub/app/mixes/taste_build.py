"""A listener's taste profile built from what they did: v1 scored here by the weights of `app.mixes.taste`, v2
calculated by `app.mixes.taste_math` from the snapshot of their events."""

from __future__ import annotations

import asyncio
import copy
import time
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.catalog import track_records
from app.catalog.models import CATALOGS, CatalogTrack
from app.config import get_settings
from app.favorites import snapshot
from app.favorites_navidrome import reconcile
from app.library import artists as artist_names
from app.library.owned import quiet
from app.mixes import taste_snapshot
from app.mixes.embedder import song_key
from app.mixes.taste import (
    EARLY_SKIP_S,
    HISTORY_DAYS,
    W_DISLIKE,
    W_FINISH,
    W_LIKE,
    W_SKIP,
    Profile,
    TasteTrack,
    artist_key,
    decay,
    heard_seconds,
    skip_weight,
)
from app.mixes.taste_math import calculate_profile
from app.models.accounts import User
from app.models.base import utcnow
from app.models.downloads import DownloadItem
from app.models.library import Track, TrackFile
from app.models.mixes import MixSettings
from app.models.plays import Dislike, PlayEvent
from app.plays import user_events
from app.song_ids import Ids
from app.taste_exclusions import load_excluded_set
from app.taste_exclusions import on_change as on_exclusions_change

PROFILE_CACHE_TTL_S = 300.0
_profile_cache: dict[tuple[int, str, str], tuple[float, tuple[object, ...], Profile, bool]] = {}


async def _profile_stamp(s: AsyncSession, user_id: int) -> tuple[object, ...]:
    """Lightweight per-user DB freshness stamp so likes, dislikes, plays, downloads, and mix settings never go stale."""
    ev_cnt, ev_max = (await s.execute(
        select(func.count(PlayEvent.id), func.max(PlayEvent.id)).where(
            PlayEvent.user_id == user_id,
            PlayEvent.kind.not_in(("progress", "interrupted", "error")),
        )
    )).one()
    dl_cnt, dl_max = (await s.execute(
        select(func.count(Dislike.id), func.max(Dislike.id)).where(Dislike.user_id == user_id)
    )).one()
    dn_cnt, dn_max, dn_upd = (await s.execute(
        select(func.count(DownloadItem.id), func.max(DownloadItem.id), func.max(DownloadItem.updated_at)).where(
            DownloadItem.user_id == user_id,
            DownloadItem.status == "done",
        )
    )).one()
    ms_upd = await s.scalar(select(MixSettings.updated_at).where(MixSettings.user_id == user_id))
    excl = await load_excluded_set(s, user_id)
    return (int(ev_cnt or 0), ev_max, int(dl_cnt or 0), dl_max, int(dn_cnt or 0), dn_max, dn_upd, ms_upd, excl.digest)


def clear_profile_cache(user_id: int | None = None) -> None:
    if user_id is None:
        _profile_cache.clear()
        return
    for key in [k for k in _profile_cache if k[0] == user_id]:
        _profile_cache.pop(key, None)


on_exclusions_change(clear_profile_cache)


async def build_cached_profile(
    s: AsyncSession, user: User, *, model: str = "v1", timezone: str | None = None,
) -> tuple[Profile, bool]:
    """Return `(profile, prepared)` using a short TTL cache guarded by a lightweight DB freshness stamp."""
    tz = timezone or get_settings().timezone
    key = (user.id, model, tz)
    stamp = await _profile_stamp(s, user.id)
    now_m = time.monotonic()
    hit = _profile_cache.get(key)
    if hit is not None and now_m - hit[0] < PROFILE_CACHE_TTL_S and hit[1] == stamp:
        return copy.copy(hit[2]), hit[3]
    profile = await build_profile(s, user, model=model, timezone=tz)
    _profile_cache[key] = (now_m, stamp, copy.copy(profile), False)
    return copy.copy(profile), False


def cache_prepared_profile(user_id: int, model: str, profile: Profile, *, timezone: str | None = None) -> None:
    """Update an active cached profile with its prepared v2 geometry without creating a taste_select import cycle."""
    tz = timezone or get_settings().timezone
    key = (user_id, model, tz)
    hit = _profile_cache.get(key)
    if hit is not None:
        _profile_cache[key] = (hit[0], hit[1], copy.copy(profile), True)


class _Builder:
    def __init__(self, s: AsyncSession, p: Profile):
        self.s, self.p = s, p
        self.ids = Ids(s)

    async def track(self, ref: str | None, nd: str | None) -> TasteTrack | None:
        ref, nd = await self.ids.complete(ref, nd)
        if not (ref or nd):
            return None
        for k in (ref, song_key(nd) if nd else None):
            if k and (key := self.p.by_id.get(k)):
                t = self.p.tracks[key]
                t.ref, t.nd_song_id = t.ref or ref, t.nd_song_id or nd
                self._index(t)
                return t
        t = TasteTrack(key=song_key(nd) if nd else ref or "", ref=ref, nd_song_id=nd)
        self.p.tracks[t.key] = t
        self._index(t)
        return t

    def _index(self, t: TasteTrack) -> None:
        for k in (t.ref, song_key(t.nd_song_id) if t.nd_song_id else None, t.fp or None):
            if k:
                self.p.by_id.setdefault(k, t.key)


async def catalog_info(refs: list[str]) -> dict[str, CatalogTrack]:
    """Catalog records the profile knows only by their external references."""
    sem = asyncio.Semaphore(4)

    async def one(ref: str) -> tuple[str, CatalogTrack | None]:
        if ref.partition(":")[0] not in CATALOGS:
            return ref, None
        async with sem:
            return ref, await track_records.catalog_track(ref)

    return {r: t for r, t in await asyncio.gather(*(one(r) for r in refs)) if t is not None}


async def build_profile(s: AsyncSession, user: User, now: datetime | None = None,
                        starred: list[dict[str, Any]] | None = None, *, model: str = "v1",
                        timezone: str | None = None) -> Profile:
    """v1 scoring with permanent, deduplicated favorite state. `starred` is an optional successful snapshot."""
    now = now or utcnow()
    if model == "v2":
        snap = await taste_snapshot.load_snapshot(s, user.id, now=now)
        return await asyncio.to_thread(
            calculate_profile, snap, now=now, timezone=timezone or get_settings().timezone,
        )
    if model != "v1":
        raise ValueError("online taste model must be v1 or v2")
    p = Profile(user_id=user.id, now=now)
    b = _Builder(s, p)

    # An explicitly supplied successful snapshot is useful for isolated callers/tests.
    # Ordinary profile reads use the local ledger and never reinterpret network errors as unstars.
    if starred is not None:
        await reconcile(s, user, {"song": starred}, now=now)
    excl = await load_excluded_set(s, user.id)
    favorites = await snapshot(s, user.id, now)
    late_skips: list[tuple[TasteTrack, float, float]] = []  # skips after 30 s without the length in the event

    events = [
        e for e in await user_events(s, user.id, HISTORY_DAYS, now=now)
        if not (excl and e.target_type == "track" and excl.matches(track_id=e.track_id, ref=e.ref, nd_song_id=e.nd_song_id))
    ]
    await b.ids.prime([(e.ref, e.nd_song_id) for e in events if e.target_type == "track"] +
                      [(x.ref, x.nd_id) for x in favorites.values() if x.target_type == "track"])
    for e in events:
        if e.target_type != "track" or e.kind not in ("start", "skip", "finish"):
            continue  # the `dislikes` table is the truth
        t = await b.track(e.ref, e.nd_song_id)
        if t is None:
            continue
        d = decay(e.ts, now)
        t.last_event = max(t.last_event or e.ts, e.ts)
        if e.kind in ("start", "skip", "finish"):
            t.last_played = max(t.last_played or e.ts, e.ts)
        heard = heard_seconds(e.position_s, e.listened_ms)
        if e.kind == "finish":
            t.score += W_FINISH * d
        elif e.kind == "skip" and heard is not None and heard < EARLY_SKIP_S:
            t.score += W_SKIP * d
        elif e.kind == "skip" and heard is not None:
            if e.duration_s:
                t.score += skip_weight(heard, e.duration_s) * d
            else:
                late_skips.append((t, heard, d))
        if e.kind == "finish" or (e.kind == "skip" and (heard or 0) >= EARLY_SKIP_S):
            p.artist_listens[t.key] = p.artist_listens.get(t.key, 0) + 1  # per track for now, per artist below

    for state in favorites.values():
        if state.target_type != "track" or not state.liked:
            continue
        if excl and excl.matches_aliases(state.aliases or (), ref=state.ref, nd_song_id=state.nd_id):
            continue
        t = await b.track(state.ref, state.nd_id)
        if t is None:
            continue
        t.liked = True
        if state.since and state.since >= now - timedelta(days=HISTORY_DAYS):
            t.score += W_LIKE * decay(state.since, now)
        t.last_event = max(filter(None, [t.last_event, state.since]), default=None)
        data = state.data or {}
        t.artist, t.title = t.artist or data.get("artist") or "", t.title or data.get("title") or ""
        b._index(t)

    rows = (await s.execute(select(DownloadItem, Track).join(Track, Track.id == DownloadItem.track_id)
                            .where(DownloadItem.user_id == user.id, DownloadItem.status == "done"))).all()
    for item, tr in rows:
        if quiet(item.query_json):
            continue
        dl_ref = (item.query_json.get("meta") or {}).get("track_ref")
        tr_nd = tr.nd_song_id
        if excl and excl.matches(track_id=tr.id, ref=dl_ref, nd_song_id=tr_nd):
            continue
        t = await b.track(dl_ref, tr_nd)
        if t is None or t.downloaded:
            continue
        t.downloaded = True  # no weight of its own (M4)
        t.last_event = max(filter(None, [t.last_event, item.created_at]), default=None)

    for d in (await s.execute(select(Dislike).where(Dislike.user_id == user.id))).scalars():
        if d.artist_ref:  # the whole artist: every record a catalog keeps of them, every spelling
            refs, names = await artist_names.whole(s, d.artist_ref, d.artist)
            p.disliked_artist_refs.update(refs)
            p.disliked_artists.update(artist_key(n) for n in names if n)
            continue
        p.disliked_ids.update(k for k in (d.ref, song_key(d.nd_song_id) if d.nd_song_id else None) if k)
        t = await b.track(d.ref, d.nd_song_id)
        if t is not None:
            t.score += W_DISLIKE * decay(d.created_at, now)
            t.artist, t.title = t.artist or d.artist or "", t.title or d.title or ""
            b._index(t)

    await _names(s, p, b)
    for t, pos, d in late_skips:  # the length of the library file or the catalog track
        t.score += skip_weight(pos, t.duration_s) * d
    for t in p.tracks.values():
        if not t.artist:
            continue
        a = artist_key(t.artist)
        p.artist_names.setdefault(a, t.artist)
        p.artists[a] = p.artists.get(a, 0.0) + t.score
    listens: dict[str, int] = {}
    for key, n in p.artist_listens.items():
        if (t := p.tracks.get(key)) and t.artist:
            listens[artist_key(t.artist)] = listens.get(artist_key(t.artist), 0) + n
    p.artist_listens = listens
    settings = await s.get(MixSettings, user.id)
    p.picked_artists = list(settings.artists_json or []) if settings else []
    return p


async def _names(s: AsyncSession, p: Profile, b: _Builder) -> None:
    """Artist and title of every track: the library's, else the catalog's."""
    songs = [t.nd_song_id for t in p.tracks.values() if t.nd_song_id]
    lib: dict[str, tuple[str, str, int | None, str | None]] = {}
    for i in range(0, len(songs), 500):
        rows = (await s.execute(
            select(TrackFile.nd_song_id, Track.artist, Track.title, Track.duration_s, Track.ref)
            .join(Track, Track.id == TrackFile.track_id)
            .where(TrackFile.main, TrackFile.nd_song_id.in_(songs[i:i + 500]))
        )).all()
        for nd_id, artist, title, duration_s, ref in rows:
            if nd_id:
                lib[nd_id] = (artist, title, duration_s, ref)
    for t in p.tracks.values():
        if t.nd_song_id and (tr := lib.get(t.nd_song_id)):
            artist, title, duration_s, ref = tr
            t.artist, t.title, t.duration_s = artist, title, duration_s
            if not t.ref and ref and ref.partition(":")[0] in CATALOGS:
                t.ref = ref
    need = [t.ref for t in p.tracks.values() if t.ref and (not t.artist or t.score > 0)]
    info = await catalog_info(list(dict.fromkeys(need)))
    for t in p.tracks.values():
        if t.ref and (ct := info.get(t.ref)):
            t.track = ct
            if not t.artist:
                t.artist, t.title, t.duration_s = ct.artist, ct.title, ct.duration_s
        b._index(t)
