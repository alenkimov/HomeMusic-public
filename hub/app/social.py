"""Social profiles, online presence, taste compatibility (Euler/Venn), and 2D Community Taste Map."""

from __future__ import annotations

import math
import time
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app import avatars, playlists, social_share, stats_sql
from app.avatars import AVATAR_PX as AVATAR_PX
from app.avatars import BANNER_H as BANNER_H
from app.avatars import BANNER_W as BANNER_W
from app.avatars import IMAGE_MAX_BYTES as IMAGE_MAX_BYTES
from app.avatars import avatar_url as avatar_url
from app.avatars import banner_url as banner_url
from app.avatars import prepare_avatar as prepare_avatar
from app.avatars import prepare_banner as prepare_banner
from app.listening_summary import listened_threshold_ms
from app.models.accounts import User
from app.models.artists import Artist, TrackArtist
from app.models.base import utcnow
from app.models.library import Track
from app.models.playlists import Playlist, PlaylistItem, SavedPlaylist
from app.models.plays import PlayEvent
from app.models.tags import Tag, TrackTag
from app.playback_devices import online_user_ids
from app.taste_exclusions import load_all_excluded_sets
from app.taste_exclusions import on_change as on_exclusions_change

ONLINE_WINDOW_S = 180
TASTE_CACHE_TTL_S = 120.0

_MONTHS_RU = (
    "янв", "фев", "мар", "апр", "май", "июн",
    "июл", "авг", "сен", "окт", "ноя", "дек",
)


def online_status(
    target: User,
    viewer: User,
    *,
    active_ids: set[int] | None = None,
    now: datetime | None = None,
) -> tuple[bool, datetime | None, str]:
    """Return `(is_online, visible_last_seen, telegram_style_label)` respecting `target.show_online`."""
    can_see_exact = target.show_online or target.id == viewer.id or viewer.is_admin
    if not can_see_exact:
        return False, None, "был(а) недавно"

    now = now or utcnow()
    active = active_ids if active_ids is not None else online_user_ids()
    seen = target.last_seen_at
    if target.id in active or (seen is not None and (now - seen).total_seconds() <= ONLINE_WINDOW_S):
        return True, seen or now, "в сети"
    if seen is None:
        return False, None, "давно не заходил(а)"

    delta_s = max(0.0, (now - seen).total_seconds())
    if delta_s < 60:
        return False, seen, "был(а) только что"
    if delta_s < 3600:
        mins = max(1, int(delta_s // 60))
        return False, seen, f"был(а) {mins} мин назад"
    if delta_s < 86400:
        hrs = max(1, int(delta_s // 3600))
        return False, seen, f"был(а) {hrs} ч назад"
    if delta_s < 172800:
        return False, seen, "был(а) вчера"
    return False, seen, f"был(а) {seen.day} {_MONTHS_RU[seen.month - 1]}"


@dataclass
class UserTaste:
    user_id: int
    track_weights: dict[int, float] = field(default_factory=dict)
    liked_tracks: set[int] = field(default_factory=set)
    artist_weights: dict[int, float] = field(default_factory=dict)
    vibe_weights: dict[str, float] = field(default_factory=dict)
    genre_weights: dict[str, float] = field(default_factory=dict)
    plays_count: int = 0
    listened_ms: int = 0


@dataclass
class TasteSnapshot:
    loaded_at: float
    users: dict[int, UserTaste]
    artist_names: dict[int, str]
    track_primary_artist: dict[int, int]


_taste_cache: TasteSnapshot | None = None


def invalidate_taste_cache() -> None:
    global _taste_cache
    _taste_cache = None


def _on_exclusions_changed(_user_id: int) -> None:
    invalidate_taste_cache()


on_exclusions_change(_on_exclusions_changed)


async def load_all_tastes(s: AsyncSession) -> TasteSnapshot:
    """Batch-load lightweight taste vectors for all users in 4 fast SQL queries (cached 2 min)."""
    global _taste_cache
    now_mono = time.monotonic()
    if _taste_cache is not None and (now_mono - _taste_cache.loaded_at) < TASTE_CACHE_TTL_S:
        return _taste_cache

    tastes: dict[int, UserTaste] = {}

    def get_u(uid: int) -> UserTaste:
        u = tastes.get(uid)
        if u is None:
            u = UserTaste(user_id=uid)
            tastes[uid] = u
        return u

    all_track_ids: set[int] = set()
    excluded = await load_all_excluded_sets(s)

    # 1. Liked tracks per user
    liked_rows = (await s.execute(
        select(Playlist.user_id, PlaylistItem.track_id)
        .join(PlaylistItem, PlaylistItem.playlist_id == Playlist.id)
        .where(Playlist.kind == "liked")
    )).all()
    for uid, tid in liked_rows:
        if (ex := excluded.get(uid)) and ex.matches(track_id=tid):
            continue
        u = get_u(uid)
        u.liked_tracks.add(tid)
        u.track_weights[tid] = u.track_weights.get(tid, 0.0) + 2.0
        all_track_ids.add(tid)

    # 2. Deduplicated plays in the last 365 days (matches `stats_sql.play_event_listens` 1-for-1).
    now = utcnow()
    since = now - timedelta(days=365)
    meta_dur = stats_sql.meta_duration_expr()
    pb_rows = (await s.execute(
        select(
            PlayEvent.user_id,
            func.max(PlayEvent.listened_ms),
            func.coalesce(func.max(PlayEvent.duration_s).filter(PlayEvent.duration_s > 0), func.max(meta_dur)),
            stats_sql.first_non_null(PlayEvent.track_id),
            stats_sql.first_non_null(PlayEvent.nd_song_id),
            stats_sql.first_non_null(PlayEvent.ref),
        )
        .where(
            PlayEvent.ts >= since - timedelta(days=1),
            PlayEvent.ts <= now,
            PlayEvent.kind.in_(stats_sql.LISTEN_KINDS),
            PlayEvent.superseded_scrobble.is_(False),
            PlayEvent.playback_id.is_not(None),
            PlayEvent.device_id.is_not(None),
        )
        .group_by(PlayEvent.user_id, PlayEvent.device_id, PlayEvent.playback_id)
        .having(func.max(PlayEvent.listened_ms) >= stats_sql.TOUCHED_MS, func.min(PlayEvent.ts) >= since)
    )).all()
    user_track_counts: dict[tuple[int, int], int] = defaultdict(int)
    for uid, max_ms, dur, tid, nd, ref in pb_rows:
        if max_ms is None:
            continue
        if (ex := excluded.get(uid)) and ex.matches(track_id=tid, ref=ref, nd_song_id=nd):
            continue
        ms_i = int(max_ms)
        u = get_u(uid)
        u.listened_ms += ms_i
        if ms_i >= listened_threshold_ms(dur):
            u.plays_count += 1
            if tid is not None:
                user_track_counts[uid, tid] += 1

    sc_rows = (await s.execute(
        select(
            PlayEvent.user_id,
            PlayEvent.track_id,
            func.coalesce(func.nullif(PlayEvent.duration_s, 0), Track.duration_s, 0),
            PlayEvent.nd_song_id,
            PlayEvent.ref,
        )
        .outerjoin(Track, Track.id == PlayEvent.track_id)
        .where(
            PlayEvent.ts >= since,
            PlayEvent.ts <= now,
            PlayEvent.kind == "finish",
            PlayEvent.client == "navidrome",
            PlayEvent.superseded_scrobble.is_(False),
            or_(PlayEvent.playback_id.is_(None), PlayEvent.device_id.is_(None)),
        )
    )).all()
    for uid, tid, dur_s, nd, ref in sc_rows:
        if (ex := excluded.get(uid)) and ex.matches(track_id=tid, ref=ref, nd_song_id=nd):
            continue
        u = get_u(uid)
        u.plays_count += 1
        u.listened_ms += int(float(dur_s or 0) * 1000)
        if tid is not None:
            user_track_counts[uid, tid] += 1

    for (uid, tid), cnt in user_track_counts.items():
        u = get_u(uid)
        u.track_weights[tid] = u.track_weights.get(tid, 0.0) + min(5.0, 0.5 * cnt)
        all_track_ids.add(tid)

    artist_names: dict[int, str] = {}
    track_artists: dict[int, list[int]] = defaultdict(list)
    track_primary_artist: dict[int, int] = {}
    track_vibes: dict[int, list[tuple[str, str]]] = defaultdict(list)  # tid -> [(group, name)]

    if all_track_ids:
        tids_list = list(all_track_ids)
        chunk = 4000
        for i in range(0, len(tids_list), chunk):
            part = tids_list[i:i + chunk]
            ta_rows = (await s.execute(
                select(TrackArtist.track_id, Artist.id, Artist.name, TrackArtist.position)
                .join(Artist, Artist.id == TrackArtist.artist_id)
                .where(TrackArtist.track_id.in_(part), Artist.merged_into_id.is_(None))
                .order_by(TrackArtist.track_id, TrackArtist.position)
            )).all()
            for tid, aid, aname, _pos in ta_rows:
                artist_names[aid] = aname
                track_artists[tid].append(aid)
                track_primary_artist.setdefault(tid, aid)

            tt_rows = (await s.execute(
                select(TrackTag.track_id, Tag.group, Tag.name)
                .join(Tag, Tag.id == TrackTag.tag_id)
                .where(TrackTag.track_id.in_(part), Tag.group.in_(("genre", "mood", "context")))
            )).all()
            for tid, grp, tname in tt_rows:
                track_vibes[tid].append((grp, tname))

            # Fallback genre from Track.genre if no TrackTag genres exist
            tr_genres = (await s.execute(
                select(Track.id, Track.genre)
                .where(Track.id.in_(part), Track.genre.is_not(None))
            )).all()
            for tid, g in tr_genres:
                if g and not any(grp == "genre" for grp, _ in track_vibes.get(tid, ())):
                    clean_g = g.strip()
                    if clean_g:
                        track_vibes[tid].append(("genre", clean_g))

    for u in tastes.values():
        for tid, w in u.track_weights.items():
            aids = track_artists.get(tid)
            if aids:
                share = w / math.sqrt(len(aids))
                for aid in aids:
                    u.artist_weights[aid] = u.artist_weights.get(aid, 0.0) + share
            for grp, tname in track_vibes.get(tid, ()):
                vkey = f"{grp}:{tname.casefold()}"
                u.vibe_weights[vkey] = u.vibe_weights.get(vkey, 0.0) + w
                if grp == "genre":
                    u.genre_weights[tname] = u.genre_weights.get(tname, 0.0) + w

    snap = TasteSnapshot(
        loaded_at=now_mono,
        users=tastes,
        artist_names=artist_names,
        track_primary_artist=track_primary_artist,
    )
    _taste_cache = snap
    return snap


def cosine_sparse(a: dict, b: dict) -> float:
    if not a or not b:
        return 0.0
    if len(a) > len(b):
        a, b = b, a
    dot = 0.0
    for k, va in a.items():
        vb = b.get(k)
        if vb:
            dot += va * vb
    if dot <= 0.0:
        return 0.0
    na = math.sqrt(sum(v * v for v in a.values()))
    nb = math.sqrt(sum(v * v for v in b.values()))
    if na <= 0.0 or nb <= 0.0:
        return 0.0
    return min(1.0, max(0.0, dot / (na * nb)))


def raw_similarity(a: UserTaste | None, b: UserTaste | None) -> tuple[float | None, float, float, float]:
    """Return `(combined_raw_0_1, artist_sim, vibe_sim, track_sim)` or `(None, 0, 0, 0)` if insufficient data."""
    if a is None or b is None or len(a.track_weights) < 3 or len(b.track_weights) < 3:
        return None, 0.0, 0.0, 0.0
    a_sim = cosine_sparse(a.artist_weights, b.artist_weights)
    v_sim = cosine_sparse(a.vibe_weights, b.vibe_weights)
    t_sim = cosine_sparse(a.track_weights, b.track_weights)
    if a.vibe_weights and b.vibe_weights:
        raw = 0.45 * a_sim + 0.30 * v_sim + 0.25 * t_sim
    else:
        raw = 0.65 * a_sim + 0.35 * t_sim
    return min(1.0, max(0.0, raw)), a_sim, v_sim, t_sim


def score_pct_from_raw(raw: float | None) -> int | None:
    if raw is None:
        return None
    if raw >= 0.995:
        return 100
    if raw <= 0.001:
        return 0
    return min(99, max(1, round(100.0 * (raw ** 0.72))))


def verdict_for(pct: int | None) -> str:
    if pct is None:
        return "Мало данных"
    if pct >= 80:
        return "Идеальное совпадение"
    if pct >= 60:
        return "На одной волне"
    if pct >= 35:
        return "Есть общие вайбы"
    return "Разные миры"


@dataclass
class CompatibilityResult:
    score_pct: int | None
    verdict: str
    artist_pct: int
    vibe_pct: int
    track_pct: int
    shared_artist_ids: list[int]
    shared_track_ids: list[int]
    discover_track_ids: list[int]
    my_tracks_count: int
    their_tracks_count: int
    shared_tracks_count: int
    my_only_artist_ids: list[int] = field(default_factory=list)
    their_only_artist_ids: list[int] = field(default_factory=list)
    my_only_genres: list[str] = field(default_factory=list)
    shared_genres: list[str] = field(default_factory=list)
    their_only_genres: list[str] = field(default_factory=list)


def _fold_genres(weights: dict[str, float]) -> dict[str, tuple[str, float]]:
    """Group genre weights case-insensitively, summing weights and preserving the strongest display name."""
    grouped: dict[str, tuple[str, float, float]] = {}
    for name, w in weights.items():
        key = name.casefold()
        prev = grouped.get(key)
        if prev is None:
            grouped[key] = (name, w, w)
        else:
            best_name, best_w, total_w = prev
            grouped[key] = (name if w > best_w else best_name, max(w, best_w), total_w + w)
    return {k: (name, total_w) for k, (name, _, total_w) in grouped.items()}


def compute_compatibility(
    me: UserTaste | None,
    other: UserTaste | None,
    track_primary_artist: dict[int, int],
) -> CompatibilityResult:
    raw, a_sim, v_sim, t_sim = raw_similarity(me, other)
    pct = score_pct_from_raw(raw)
    me_g_by_key = _fold_genres(me.genre_weights if me else {})
    other_g_by_key = _fold_genres(other.genre_weights if other else {})
    if me is None or other is None:
        return CompatibilityResult(
            score_pct=None,
            verdict=verdict_for(None),
            artist_pct=0,
            vibe_pct=0,
            track_pct=0,
            shared_artist_ids=[],
            shared_track_ids=[],
            discover_track_ids=[],
            my_tracks_count=len(me.track_weights) if me else 0,
            their_tracks_count=len(other.track_weights) if other else 0,
            shared_tracks_count=0,
            my_only_artist_ids=[
                aid for aid, _ in sorted((me.artist_weights if me else {}).items(), key=lambda kv: (-kv[1], kv[0]))[:6]
            ],
            their_only_artist_ids=[
                aid for aid, _ in sorted((other.artist_weights if other else {}).items(), key=lambda kv: (-kv[1], kv[0]))[:6]
            ],
            my_only_genres=[
                name for name, _ in sorted(me_g_by_key.values(), key=lambda kv: (-kv[1], kv[0]))[:6]
            ],
            shared_genres=[],
            their_only_genres=[
                name for name, _ in sorted(other_g_by_key.values(), key=lambda kv: (-kv[1], kv[0]))[:6]
            ],
        )

    shared_artist_keys = me.artist_weights.keys() & other.artist_weights.keys()
    shared_artists = [
        (aid, math.sqrt(me.artist_weights[aid] * other.artist_weights[aid]))
        for aid in shared_artist_keys
    ]
    shared_artists.sort(key=lambda x: (-x[1], x[0]))

    my_only_artists = [
        (aid, w) for aid, w in me.artist_weights.items() if aid not in shared_artist_keys
    ]
    my_only_artists.sort(key=lambda x: (-x[1], x[0]))

    their_only_artists = [
        (aid, w) for aid, w in other.artist_weights.items() if aid not in shared_artist_keys
    ]
    their_only_artists.sort(key=lambda x: (-x[1], x[0]))

    shared_g_keys = me_g_by_key.keys() & other_g_by_key.keys()

    shared_genres_ranked = [
        (me_g_by_key[k][0], math.sqrt(me_g_by_key[k][1] * other_g_by_key[k][1]))
        for k in shared_g_keys
    ]
    shared_genres_ranked.sort(key=lambda x: (-x[1], x[0]))

    my_only_genres_ranked = [
        (name, w) for k, (name, w) in me_g_by_key.items() if k not in shared_g_keys
    ]
    my_only_genres_ranked.sort(key=lambda x: (-x[1], x[0]))

    their_only_genres_ranked = [
        (name, w) for k, (name, w) in other_g_by_key.items() if k not in shared_g_keys
    ]
    their_only_genres_ranked.sort(key=lambda x: (-x[1], x[0]))

    shared_tracks_all = [
        (tid, math.sqrt(me.track_weights[tid] * other.track_weights[tid]))
        for tid in me.track_weights.keys() & other.track_weights.keys()
    ]
    shared_tracks_all.sort(key=lambda x: (-x[1], x[0]))

    # Recommendations from `other` that `me` hasn't heard/liked yet (max 2 per artist)
    unheard = [
        (tid, w + (1.5 if tid in other.liked_tracks else 0.0))
        for tid, w in other.track_weights.items()
        if tid not in me.track_weights
    ]
    unheard.sort(key=lambda x: (-x[1], x[0]))
    discover: list[int] = []
    per_artist: dict[int, int] = {}
    for tid, _score in unheard:
        aid = track_primary_artist.get(tid)
        if aid is not None:
            if per_artist.get(aid, 0) >= 2:
                continue
            per_artist[aid] = per_artist.get(aid, 0) + 1
        discover.append(tid)
        if len(discover) >= 10:
            break

    return CompatibilityResult(
        score_pct=pct,
        verdict=verdict_for(pct),
        artist_pct=round(a_sim * 100),
        vibe_pct=round(v_sim * 100),
        track_pct=round(t_sim * 100),
        shared_artist_ids=[aid for aid, _ in shared_artists[:10]],
        shared_track_ids=[tid for tid, _ in shared_tracks_all[:8]],
        discover_track_ids=discover,
        my_tracks_count=len(me.track_weights),
        their_tracks_count=len(other.track_weights),
        shared_tracks_count=len(shared_tracks_all),
        my_only_artist_ids=[aid for aid, _ in my_only_artists[:6]],
        their_only_artist_ids=[aid for aid, _ in their_only_artists[:6]],
        my_only_genres=[g for g, _ in my_only_genres_ranked[:6]],
        shared_genres=[g for g, _ in shared_genres_ranked[:6]],
        their_only_genres=[g for g, _ in their_only_genres_ranked[:6]],
    )


def _jacobi_eigen_top2(mat: list[list[float]]) -> list[tuple[float, list[float]]]:
    """Deterministic Jacobi symmetric eigensolver returning top 2 `(eigenvalue, eigenvector)` pairs."""
    n = len(mat)
    a = [row[:] for row in mat]
    v = [[1.0 if i == j else 0.0 for j in range(n)] for i in range(n)]
    max_sweeps = min(40, max(12, n * 3))
    for _ in range(max_sweeps):
        max_val = 0.0
        p, q = 0, 1
        for i in range(n):
            for j in range(i + 1, n):
                val = abs(a[i][j])
                if val > max_val:
                    max_val = val
                    p, q = i, j
        if max_val < 1e-9:
            break
        app, aqq, apq = a[p][p], a[q][q], a[p][q]
        tau = (aqq - app) / (2.0 * apq)
        t = (1.0 if tau >= 0 else -1.0) / (abs(tau) + math.sqrt(1.0 + tau * tau))
        c = 1.0 / math.sqrt(1.0 + t * t)
        s = t * c
        a[p][p] = app - t * apq
        a[q][q] = aqq + t * apq
        a[p][q] = a[q][p] = 0.0
        for r in range(n):
            if r != p and r != q:
                arp, arq = a[r][p], a[r][q]
                a[r][p] = a[p][r] = c * arp - s * arq
                a[r][q] = a[q][r] = s * arp + c * arq
        for r in range(n):
            vrp, vrq = v[r][p], v[r][q]
            v[r][p] = c * vrp - s * vrq
            v[r][q] = s * vrp + c * vrq

    pairs = [(a[i][i], [v[r][i] for r in range(n)]) for i in range(n)]
    pairs.sort(key=lambda item: -item[0])
    # Fix sign deterministically so layout doesn't flip between refreshes
    out: list[tuple[float, list[float]]] = []
    for eig, vec in pairs[:2]:
        for x in vec:
            if abs(x) > 1e-6:
                if x < 0:
                    vec = [-u for u in vec]
                break
        out.append((eig, vec))
    return out


def mds_2d(sim_matrix: list[list[float]]) -> list[tuple[float, float]]:
    """Project an N×N similarity matrix into deterministic 2D coordinates in `[-0.75, 0.75]^2`."""
    n = len(sim_matrix)
    if n == 0:
        return []
    if n == 1:
        return [(0.0, 0.0)]
    if n == 2:
        dist = max(0.22, min(0.72, 0.72 * (1.0 - sim_matrix[0][1])))
        return [(-dist / 2.0, 0.0), (dist / 2.0, 0.0)]

    # D^2_ij = 2 * (1 - S_ij)
    d2 = [[0.0 if i == j else max(0.0, 2.0 * (1.0 - sim_matrix[i][j])) for j in range(n)] for i in range(n)]
    row_mean = [sum(row) / n for row in d2]
    total_mean = sum(row_mean) / n
    b = [
        [-0.5 * (d2[i][j] - row_mean[i] - row_mean[j] + total_mean) for j in range(n)]
        for i in range(n)
    ]

    top2 = _jacobi_eigen_top2(b)
    l0 = max(top2[0][0], 0.0)
    l1 = max(top2[1][0], 0.0) if len(top2) > 1 else 0.0
    v0 = top2[0][1]
    v1 = top2[1][1] if len(top2) > 1 else [0.0] * n

    pts: list[list[float]] = []
    for i in range(n):
        x = v0[i] * math.sqrt(l0)
        y = v1[i] * math.sqrt(l1)
        pts.append([x, y])

    # Normalize into [-0.70, 0.70]
    max_r = max((math.hypot(x, y) for x, y in pts), default=0.0)
    if max_r > 1e-6:
        scale = 0.70 / max_r
        for p in pts:
            p[0] *= scale
            p[1] *= scale
    else:
        for i, p in enumerate(pts):
            ang = 2.0 * math.pi * i / n
            p[0] = 0.45 * math.cos(ang)
            p[1] = 0.45 * math.sin(ang)

    # Gentle deterministic anti-overlap repulsion so avatars never stack on top of each other
    min_dist = 0.17
    for _ in range(18):
        moved = False
        for i in range(n):
            for j in range(i + 1, n):
                dx = pts[j][0] - pts[i][0]
                dy = pts[j][1] - pts[i][1]
                d = math.hypot(dx, dy)
                if d < min_dist:
                    if d < 1e-6:
                        ang = (i * 2.39996 + j * 1.1) % (2.0 * math.pi)
                        dx, dy, d = math.cos(ang), math.sin(ang), 1.0
                    push = (min_dist - d) * 0.52
                    ux, uy = dx / d, dy / d
                    pts[i][0] -= ux * push
                    pts[i][1] -= uy * push
                    pts[j][0] += ux * push
                    pts[j][1] += uy * push
                    moved = True
        if not moved:
            break

    # Clamp smoothly inside radius 0.76
    max_r = max((math.hypot(x, y) for x, y in pts), default=0.0)
    if max_r > 0.76:
        s_cl = 0.76 / max_r
        for p in pts:
            p[0] *= s_cl
            p[1] *= s_cl

    return [(round(p[0], 4), round(p[1], 4)) for p in pts]


def genre_anchors_for_map(
    coords: dict[int, tuple[float, float]],
    tastes: dict[int, UserTaste],
    *,
    limit: int = 8,
) -> list[tuple[str, float, float]]:
    """Place top community genre labels around the perimeter circle at the weighted mean angle of their listeners."""
    genre_totals: dict[str, float] = defaultdict(float)
    genre_vec: dict[str, list[float]] = defaultdict(lambda: [0.0, 0.0])

    for uid, (x, y) in coords.items():
        u = tastes.get(uid)
        if not u or not u.genre_weights:
            continue
        r = math.hypot(x, y)
        ux, uy = (x / r, y / r) if r > 1e-4 else (1.0, 0.0)
        total_g = sum(u.genre_weights.values()) or 1.0
        for gname, w in u.genre_weights.items():
            share = w / total_g
            genre_totals[gname] += share
            genre_vec[gname][0] += ux * share
            genre_vec[gname][1] += uy * share

    top_genres = sorted(genre_totals.items(), key=lambda kv: (-kv[1], kv[0]))[:limit]
    placed: list[tuple[str, float]] = []
    for gname, _tot in top_genres:
        vx, vy = genre_vec[gname]
        ang = math.atan2(vy, vx) if math.hypot(vx, vy) > 1e-5 else 0.0
        placed.append((gname, ang))

    # Spread angles slightly so labels don't collide around the circle
    placed.sort(key=lambda item: item[1])
    if len(placed) >= 2:
        min_gap = (2.0 * math.pi) / max(len(placed) + 2, 8)
        angles = [a for _, a in placed]
        for _ in range(8):
            for i in range(len(angles)):
                nxt = (i + 1) % len(angles)
                diff = angles[nxt] - angles[i]
                if nxt == 0:
                    diff += 2.0 * math.pi
                if diff < min_gap:
                    shift = (min_gap - diff) * 0.5
                    angles[i] -= shift
                    angles[nxt] += shift
        placed = [(placed[i][0], angles[i]) for i in range(len(placed))]

    return [(name, round(0.92 * math.cos(ang), 4), round(0.92 * math.sin(ang), 4)) for name, ang in placed]


@dataclass(frozen=True)
class ShareFriendMatch:
    user_id: int
    username: str
    avatar_url: str | None
    liked: bool
    match_pct: int | None


async def share_friends_for_track(
    s: AsyncSession,
    viewer: User,
    *,
    track: Track | None,
    artist_hint: str | None = None,
) -> tuple[list[ShareFriendMatch], list[ShareFriendMatch]]:
    """Suggest friends on the server (`show_stats == True`) who already have/heard `track` vs who would enjoy it."""
    others = list((await s.scalars(
        select(User).where(User.id != viewer.id, User.show_stats.is_(True)).order_by(User.id)
    )).all())
    if not others:
        return [], []

    snap = await load_all_tastes(s)
    my_taste = snap.users.get(viewer.id)
    tid = track.id if track is not None else None
    track_aids: set[int] = set()
    track_genres: set[str] = set()
    track_moods: set[str] = set()

    if tid is not None:
        aids_rows = (await s.scalars(
            select(Artist.id)
            .join(TrackArtist, TrackArtist.artist_id == Artist.id)
            .where(TrackArtist.track_id == tid, Artist.merged_into_id.is_(None))
        )).all()
        track_aids.update(aids_rows)

        tag_rows = (await s.execute(
            select(Tag.group, Tag.name)
            .join(TrackTag, TrackTag.tag_id == Tag.id)
            .where(TrackTag.track_id == tid, Tag.group.in_(("genre", "mood", "context")))
        )).all()
        for grp, tname in tag_rows:
            vkey = f"{grp}:{tname.casefold()}"
            if grp == "genre":
                track_genres.add(vkey)
            else:
                track_moods.add(vkey)
        if not track_genres and track is not None and track.genre:
            fb_genres, fb_moods = social_share.map_track_genre_fallback(track.genre)
            track_genres.update(fb_genres)
            track_moods.update(fb_moods)

    if not track_aids:
        raw_artist = ((track.artist if track is not None else None) or artist_hint or "").strip()
        if raw_artist:
            parts = {part.strip().casefold() for part in raw_artist.replace("&", ",").split(",") if part.strip()}
            parts.add(raw_artist.casefold())
            for aid, aname in snap.artist_names.items():
                if aname.casefold() in parts:
                    track_aids.add(aid)

    tg_keys = await avatars.load_tg_photo_keys(s, [u.id for u in others])
    has_ranked: list[tuple[tuple[int, float, int], ShareFriendMatch]] = []
    like_ranked: list[tuple[int, ShareFriendMatch]] = []

    for u in others:
        ut = snap.users.get(u.id)
        if ut is None or not ut.track_weights:
            continue
        raw_sim, _, _, _ = raw_similarity(my_taste, ut)
        compat_pct = score_pct_from_raw(raw_sim)

        if tid is not None and tid in ut.track_weights:
            is_liked = tid in ut.liked_tracks
            has_ranked.append((
                (1 if is_liked else 0, ut.track_weights[tid], compat_pct or 0),
                ShareFriendMatch(
                    user_id=u.id,
                    username=u.nd_username,
                    avatar_url=avatar_url(u, tg_keys.get(u.id)),
                    liked=is_liked,
                    match_pct=compat_pct,
                ),
            ))
            continue

        listens_artist = any(ut.artist_weights.get(aid, 0.0) > 0.0 for aid in track_aids)
        if len(ut.track_weights) < 5 and not listens_artist:
            continue

        fit_pct = social_share.score_may_like(
            ut.artist_weights,
            ut.vibe_weights,
            track_aids=track_aids,
            track_genres=track_genres,
            track_moods=track_moods,
            compat_pct=compat_pct,
        )
        if fit_pct >= 54:
            like_ranked.append((
                fit_pct,
                ShareFriendMatch(
                    user_id=u.id,
                    username=u.nd_username,
                    avatar_url=avatar_url(u, tg_keys.get(u.id)),
                    liked=False,
                    match_pct=fit_pct,
                ),
            ))

    has_ranked.sort(key=lambda item: (-item[0][0], -item[0][1], -item[0][2], item[1].username.casefold()))
    like_ranked.sort(key=lambda item: (-item[0], -(item[1].match_pct or 0), item[1].username.casefold()))
    return [m for _, m in has_ranked[:5]], [m for _, m in like_ranked[:4]]


async def all_users(s: AsyncSession) -> list[User]:
    return list((await s.scalars(select(User).order_by(User.id))).all())


async def public_playlist_counts(s: AsyncSession) -> dict[int, int]:
    return {
        uid: int(cnt)
        for uid, cnt in (await s.execute(
            select(Playlist.user_id, func.count(Playlist.id))
            .where(Playlist.kind == playlists.USER, Playlist.is_public.is_(True))
            .group_by(Playlist.user_id)
        )).all()
    }


async def profile_playlists(s: AsyncSession, target_id: int, viewer_id: int) -> tuple[list[Playlist], set[int]]:
    is_me = target_id == viewer_id
    q = select(Playlist).where(Playlist.user_id == target_id, Playlist.kind == playlists.USER)
    if not is_me:
        q = q.where(Playlist.is_public.is_(True))
    rows = list((await s.scalars(q.order_by(Playlist.position, Playlist.id))).all())
    saved_ids: set[int] = set()
    if not is_me and rows:
        saved_ids = set((await s.scalars(
            select(SavedPlaylist.playlist_id).where(
                SavedPlaylist.user_id == viewer_id,
                SavedPlaylist.playlist_id.in_([p.id for p in rows]),
            )
        )).all())
    return rows, saved_ids


async def public_tracks_map(s: AsyncSession, track_ids: Iterable[int]) -> dict[int, Track]:
    ids = list(track_ids)
    if not ids:
        return {}
    return {
        t.id: t for t in (await s.scalars(
            select(Track).where(Track.id.in_(ids), Track.personal_only.is_(False))
        )).all()
    }
