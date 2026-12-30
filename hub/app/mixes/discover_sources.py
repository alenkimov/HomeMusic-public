"""Discover Weekly v2 candidate retrieval, seed clustering, anti-slop shield, and popularity calibration."""

from __future__ import annotations

import asyncio
import logging
import math
import re
from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from app.catalog import lookup
from app.catalog.models import CatalogArtist, CatalogNotFound, CatalogTrack, split_ref
from app.errors import EXTERNAL_ERRORS
from app.matching.normalize import fingerprint, normalize_artist, split_version, version_kind
from app.matching.score import artist_sim
from app.mixes import sources, taste_select
from app.mixes.candidates import Cand
from app.mixes.taste import Profile, TasteTrack, artist_key
from app.mixes.taste_math import V2Profile
from app.services import svc

log = logging.getLogger(__name__)

PLAYLIST_COOCCURRENCE_GEN = "playlist_cooccurrence"
SCENE_2HOP_GEN = "scene_2hop"
LISTENBRAINZ_GEN = "listenbrainz"
DISCOVER_WEIGHTS: dict[str, float] = {
    LISTENBRAINZ_GEN: 1.2,
    PLAYLIST_COOCCURRENCE_GEN: 1.65,
    SCENE_2HOP_GEN: 1.3,
}

MAX_PLAYLISTS_PER_BUILD = 12
MAX_PLAYLIST_ITEMS = 100
MAX_SCENE_ARTISTS = 22
MAX_CLUSTERS = 5
MIN_CLUSTERS = 3
PLAYLIST_PARALLEL = 4
SCENE_PARALLEL = 4
MAX_CLUSTER_SHARE = 0.45

MIN_LISTENERS = 500
MIN_PLAYS = 2_000
SWEET_LOW_LISTENERS = 5_000
SWEET_HIGH_LISTENERS = 450_000
MAX_LISTENERS = 3_500_000
SWEET_LOW_PLAYS = 15_000
SWEET_HIGH_PLAYS = 6_000_000
MAX_PLAYS = 80_000_000
POP_CAL_WEIGHT = 0.75
EDGE_POP_SCORE = 0.15
UNKNOWN_POP_SCORE = 0.45

_SKIP_TOP_VERSIONS = frozenset({"live", "karaoke", "cover", "slowed", "sped up", "8d", "bass boosted"})

_FUNCTIONAL_PLAYLIST_RE = re.compile(
    r"(?<!\w)(?:instrumental|minecraft|sleep(?:ing)?|study|rain\s+sounds?|white\s+noise|brown\s+noise|"
    r"pink\s+noise|background\s+music|ost|soundtrack|lullab(?:y|ies)|relax(?:ing|ation)?|"
    r"фонов\w*|сон|для\s+сна|майнкрафт|инструментал\w*)(?!\w)",
    re.IGNORECASE,
)

_FUNCTIONAL_TEXT_RE = re.compile(
    r"(?<!\w)(?:c418|minecraft|ost|original\s+soundtrack|soundtrack|white\s+noise|brown\s+noise|pink\s+noise|"
    r"rain\s+sounds?|nature\s+sounds?|sleep\s+music|for\s+sleeping|after\s+work\s+relaxation|"
    r"relaxing\s+music|relaxation|lullab(?:y|ies)|study\s+beats|study\s+music|background\s+music|"
    r"music\s+box|streaming\s+music\s+studios|video\s+game\s+players|piano\s+tribute\s+players|"
    r"lullaby\s+baby|8[- ]?bit\s+arcade)(?!\w)",
    re.IGNORECASE,
)

_SLOP_TITLE_RE = re.compile(
    r"(?<!\w)(?:piano\s+version|piano\s+cover|acoustic\s+cover|guitar\s+cover|8[- ]?bit|lullab(?:y|ies)|"
    r"music\s+box|karaoke|tribute\s+to|originally\s+performed\s+by|made\s+famous\s+by|"
    r"white\s+noise|brown\s+noise|pink\s+noise|rain\s+sounds?|sleep\s+music|"
    r"after\s+work\s+relaxation|study\s+beats)(?!\w)|[\(\[]\s*from\s+[\"“]",
    re.IGNORECASE,
)

_SLOP_ARTIST_RE = re.compile(
    r"(?<!\w)(?:streaming\s+music\s+studios|video\s+game\s+players|relaxing\s+music|sleep\s+music|"
    r"piano\s+tribute\s+players|lullaby\s+baby|8[- ]?bit\s+arcade|tribute\s+players|tribute\s+band|"
    r"karaoke\s+players|cover\s+band|white\s+noise|rain\s+sounds?|study\s+music|baby\s+sleep|"
    r"spa\s+music|meditation\s+music|yoga\s+music)(?!\w)",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class ArtistMetrics:
    listeners: int | None = None
    plays: int | None = None


@dataclass(frozen=True)
class SeedCluster:
    cluster_id: str
    seeds: tuple[TasteTrack, ...]
    quota: int
    artist_keys: frozenset[str]
    track_keys: frozenset[str]


@dataclass
class DiscoveryContext:
    clusters: list[SeedCluster] = field(default_factory=list)
    seed_to_cluster: dict[str, str] = field(default_factory=dict)
    artist_metrics: dict[str, ArtistMetrics] = field(default_factory=dict)
    playlist_co: dict[str, int] = field(default_factory=dict)
    playlist_affinity: dict[str, float] = field(default_factory=dict)
    cand_clusters: dict[str, str] = field(default_factory=dict)

    def record_metrics(
        self,
        *,
        artist_ref: str | None = None,
        artist_name: str | None = None,
        listeners: int | None = None,
        plays: int | None = None,
    ) -> None:
        if listeners is None and plays is None:
            return
        keys = [k for k in (artist_ref, artist_key(artist_name) if artist_name else "") if k]
        for key in keys:
            prev = self.artist_metrics.get(key)
            merged_listeners = listeners if listeners is not None else (prev.listeners if prev else None)
            if prev and prev.listeners is not None and listeners is not None:
                merged_listeners = max(prev.listeners, listeners)
            merged_plays = plays if plays is not None else (prev.plays if prev else None)
            if prev and prev.plays is not None and plays is not None:
                merged_plays = max(prev.plays, plays)
            self.artist_metrics[key] = ArtistMetrics(listeners=merged_listeners, plays=merged_plays)

    def metrics_for(self, track: CatalogTrack) -> ArtistMetrics:
        ref_m = self.artist_metrics.get(track.artist_ref) if track.artist_ref else None
        key_m = self.artist_metrics.get(artist_key(track.artist)) if track.artist else None
        listeners = ref_m.listeners if ref_m and ref_m.listeners is not None else (key_m.listeners if key_m else None)
        plays_candidates = [
            v for v in (track.spotify_plays, ref_m.plays if ref_m else None, key_m.plays if key_m else None)
            if v is not None
        ]
        return ArtistMetrics(listeners=listeners, plays=max(plays_candidates) if plays_candidates else None)

    def cluster_for(self, track: CatalogTrack) -> str | None:
        return self.cand_clusters.get(track.ref) or self.cand_clusters.get(fingerprint(track.artist, track.title))


class DiscoveryOff(Exception):
    """Raised internally when a discovery source is unavailable or unconfigured."""


def is_functional_playlist_name(name: str | None) -> bool:
    return bool(name and _FUNCTIONAL_PLAYLIST_RE.search(name))


def is_functional_text(text: str | None) -> bool:
    return bool(text and _FUNCTIONAL_TEXT_RE.search(text))


def is_functional_seed(
    track: TasteTrack,
    functional_tracks: frozenset[str] = frozenset(),
    functional_artists: frozenset[str] = frozenset(),
) -> bool:
    if track.key in functional_tracks or (track.ref and track.ref in functional_tracks):
        return True
    if track.fp and track.fp in functional_tracks:
        return True
    if track.artist and artist_key(track.artist) in functional_artists:
        return True
    if is_functional_text(track.artist) or is_functional_text(track.title):
        return True
    if track.track is not None and is_functional_text(track.track.album_title):
        return True
    return False


def slop_reason(track: CatalogTrack) -> str | None:
    """Reject SEO cover farms, lullabies, karaoke, and functional relaxation tracks."""
    if _SLOP_TITLE_RE.search(track.title):
        return "slop"
    if track.album_title and _SLOP_TITLE_RE.search(track.album_title):
        return "slop"
    for name in (track.artist, *(track.artists or ())):
        if name and _SLOP_ARTIST_RE.search(name):
            return "slop"
    return None


def _log_taper(value: int, low: int, high: int) -> float:
    if value <= low:
        return EDGE_POP_SCORE
    if value >= high:
        return 1.0
    ratio = math.log(value / low) / math.log(high / low)
    return EDGE_POP_SCORE + (1.0 - EDGE_POP_SCORE) * ratio


def popularity_reject_reason(listeners: int | None, plays: int | None = None) -> str | None:
    if (listeners is not None and listeners > MAX_LISTENERS) or (plays is not None and plays > MAX_PLAYS):
        return "popular"
    if listeners is not None and listeners < MIN_LISTENERS and (plays or 0) < MIN_PLAYS:
        return "nobody"
    return None


def calibrated_popularity(listeners: int | None, plays: int | None = None) -> float:
    """Bell-curve score peaking at 1.0 in the emerging/scene sweet spot and tapering smoothly at edges."""
    if listeners is not None:
        if SWEET_LOW_LISTENERS <= listeners <= SWEET_HIGH_LISTENERS:
            return 1.0
        if listeners < SWEET_LOW_LISTENERS:
            return _log_taper(listeners, MIN_LISTENERS, SWEET_LOW_LISTENERS)
        if listeners >= MAX_LISTENERS:
            return EDGE_POP_SCORE
        ratio = math.log(listeners / SWEET_HIGH_LISTENERS) / math.log(MAX_LISTENERS / SWEET_HIGH_LISTENERS)
        return max(EDGE_POP_SCORE, 1.0 - (1.0 - EDGE_POP_SCORE) * ratio)
    if plays is not None:
        if SWEET_LOW_PLAYS <= plays <= SWEET_HIGH_PLAYS:
            return 1.0
        if plays < SWEET_LOW_PLAYS:
            return _log_taper(plays, MIN_PLAYS, SWEET_LOW_PLAYS)
        if plays >= MAX_PLAYS:
            return EDGE_POP_SCORE
        ratio = math.log(plays / SWEET_HIGH_PLAYS) / math.log(MAX_PLAYS / SWEET_HIGH_PLAYS)
        return max(EDGE_POP_SCORE, 1.0 - (1.0 - EDGE_POP_SCORE) * ratio)
    return UNKNOWN_POP_SCORE


def allocate_quotas(weights: Sequence[float], total: int) -> list[int]:
    """Apportion `total` slots proportionally across clusters with a 45% anti-monopoly cap when >= 3 clusters."""
    count = len(weights)
    if count == 0 or total <= 0:
        return [0] * count
    if count == 1:
        return [total]
    clean = [max(w, 0.01) for w in weights]
    cap = math.ceil(total * MAX_CLUSTER_SHARE) if count >= MIN_CLUSTERS else total
    quotas = [0] * count
    if count <= total:
        for i in range(count):
            quotas[i] = 1
        remaining = total - count
    else:
        remaining = total
    while remaining > 0:
        open_idx = [i for i in range(count) if quotas[i] < cap]
        if not open_idx:
            open_idx = list(range(count))
        w_sum = sum(clean[i] for i in open_idx)
        raw = [(i, remaining * clean[i] / w_sum) for i in open_idx]
        raw_map = dict(raw)
        added = 0
        for i, share in raw:
            base_step = math.floor(share)
            step = min(base_step, cap - quotas[i]) if cap < total else base_step
            if step > 0:
                quotas[i] += step
                added += step
        remaining -= added
        if remaining <= 0:
            break
        remainders = sorted(
            open_idx,
            key=lambda i: (-(raw_map[i] - math.floor(raw_map[i])), -clean[i], i),
        )
        progressed = False
        for i in remainders:
            if remaining <= 0:
                break
            if quotas[i] < cap or all(quotas[j] >= cap for j in range(count)):
                quotas[i] += 1
                remaining -= 1
                progressed = True
        if not progressed:
            break
    return quotas


def _seed_recency_weight(track: TasteTrack, now: datetime) -> float:
    ts = track.last_heard or track.last_positive or track.last_event
    if ts is None:
        return max(track.score, 0.5)
    age_days = max(0.0, (now - ts).total_seconds() / 86400.0)
    if age_days <= 14.0:
        boost = 1.6
    elif age_days <= 45.0:
        boost = 1.3
    else:
        boost = 0.85
    if track.liked or track.heard30:
        boost *= 1.15
    return max(track.score, 0.5) * boost


def _split_into_clusters(
    seeds: list[TasteTrack],
    target_clusters: int,
    seed_tags: Mapping[str, tuple[str, ...]] | None,
) -> list[list[TasteTrack]]:
    if len(seeds) <= 1 or target_clusters <= 1:
        return [seeds] if seeds else []
    buckets: dict[str, list[TasteTrack]] = defaultdict(list)
    if seed_tags:
        for t in seeds:
            tags = seed_tags.get(t.ref or t.key) or ()
            genre = next((tag[6:] for tag in tags if tag.startswith("genre:")), None)
            buckets[genre or f"artist:{artist_key(t.artist)}"].append(t)
    else:
        for t in seeds:
            buckets[artist_key(t.artist) or t.key].append(t)
    groups = sorted(buckets.values(), key=lambda g: -len(g))
    if len(groups) > target_clusters:
        merged: list[list[TasteTrack]] = [[] for _ in range(target_clusters)]
        for idx, grp in enumerate(groups):
            target = idx if idx < target_clusters else idx % target_clusters
            merged[target].extend(grp)
        return [g for g in merged if g]
    while len(groups) < target_clusters and max(len(g) for g in groups) > 1:
        largest_idx = max(range(len(groups)), key=lambda i: len(groups[i]))
        largest = groups.pop(largest_idx)
        mid = max(1, len(largest) // 2)
        groups.append(largest[:mid])
        groups.append(largest[mid:])
    return [g for g in groups if g]


def group_seed_clusters(
    p: Profile,
    seeds: list[TasteTrack],
    total_size: int,
    seed_tags: Mapping[str, tuple[str, ...]] | None = None,
) -> list[SeedCluster]:
    """Group selected seeds into 3-5 taste clusters with proportional quotas summing to `total_size`."""
    if not seeds:
        return []
    raw_groups: list[tuple[str, float, list[TasteTrack]]] = []
    if isinstance(p, V2Profile) and p.geometry is not None and p.geometry.facets:
        by_key = {t.key: t for t in seeds}
        assigned: set[str] = set()
        for facet in sorted(p.geometry.facets, key=lambda f: (-f.weight, f.id)):
            members = [by_key[k] for k in facet.members if k in by_key and k not in assigned]
            if members:
                assigned.update(t.key for t in members)
                raw_groups.append((f"facet:{facet.id}", float(facet.weight), members))
        leftover = [t for t in seeds if t.key not in assigned]
        if leftover:
            w = sum(_seed_recency_weight(t, p.now) for t in leftover) / max(
                sum(_seed_recency_weight(t, p.now) for t in seeds), 1.0
            )
            raw_groups.append(("facet:other", max(w, 0.1), leftover))
        if len(raw_groups) > MAX_CLUSTERS:
            keep = raw_groups[: MAX_CLUSTERS - 1]
            tail_seeds = [t for _, _, grp in raw_groups[MAX_CLUSTERS - 1 :] for t in grp]
            tail_weight = sum(w for _, w, _ in raw_groups[MAX_CLUSTERS - 1 :])
            keep.append(("facet:tail", tail_weight, tail_seeds))
            raw_groups = keep
    if len(raw_groups) < min(MIN_CLUSTERS, len(seeds)):
        target = min(MAX_CLUSTERS, max(MIN_CLUSTERS, math.ceil(len(seeds) / 3)), len(seeds))
        groups = _split_into_clusters(seeds, target, seed_tags)
        raw_groups = [
            (f"cluster:{i}", sum(_seed_recency_weight(t, p.now) for t in grp), grp)
            for i, grp in enumerate(groups)
        ]
    quotas = allocate_quotas([w for _, w, _ in raw_groups], total_size)
    return [
        SeedCluster(
            cluster_id=cid,
            seeds=tuple(grp),
            quota=quota,
            artist_keys=frozenset(artist_key(t.artist) for t in grp if t.artist),
            track_keys=frozenset(t.key for t in grp),
        )
        for (cid, _, grp), quota in zip(raw_groups, quotas, strict=True)
    ]


def _pick_recent_seeds(p: Profile, n: int, *, exclude_functional: bool, func_tracks: frozenset[str],
                       func_artists: frozenset[str]) -> list[TasteTrack]:
    cutoff = p.now - timedelta(days=45)
    scored: list[tuple[float, int, TasteTrack]] = []
    for t in p.tracks.values():
        if t.score <= 0 and not (t.liked or t.downloaded or (isinstance(p, V2Profile) and t.album_liked)):
            continue
        if p.disliked(ref=t.ref, nd_song_id=t.nd_song_id, artist=t.artist,
                      artist_ref=t.track.artist_ref if t.track else None):
            continue
        if exclude_functional and is_functional_seed(t, func_tracks, func_artists):
            continue
        ts = t.last_heard or t.last_positive or t.last_event
        recent_bucket = 2 if (ts and ts >= cutoff and (t.liked or t.heard30)) else (1 if (ts and ts >= cutoff) else 0)
        scored.append((_seed_recency_weight(t, p.now), recent_bucket, t))
    scored.sort(key=lambda item: (-item[1], -item[0], item[2].key))
    out: list[TasteTrack] = []
    per_artist: Counter[str] = Counter()
    for _, _, t in scored:
        ak = artist_key(t.artist) if t.artist else t.key
        if per_artist[ak] >= 2:
            continue
        per_artist[ak] += 1
        out.append(t)
        if len(out) >= n:
            break
    return out


async def select_discover_clusters(
    p: Profile,
    n: int,
    total_size: int,
    *,
    functional_tracks: frozenset[str] = frozenset(),
    functional_artists: frozenset[str] = frozenset(),
) -> list[SeedCluster]:
    """Select up to `n` recent seeds, isolating functional/OST seeds when >= 3 music seeds exist."""
    if isinstance(p, V2Profile):
        raw_music = _pick_recent_seeds(
            p, max(n * 2, 24), exclude_functional=True, func_tracks=functional_tracks, func_artists=functional_artists
        )
        raw_all = (
            raw_music
            if len(raw_music) >= 3
            else _pick_recent_seeds(
                p, max(n * 2, 24), exclude_functional=False, func_tracks=functional_tracks, func_artists=functional_artists
            )
        )
        enriched = await taste_select.enrich_selected(p, raw_all)
        music_only = [t for t in enriched if not is_functional_seed(t, functional_tracks, functional_artists)]
        chosen = music_only[:n] if len(music_only) >= 3 else enriched[:n]
        if len(chosen) < n and p.picked_artists:
            cold = await taste_select.cold_seeds(p, n - len(chosen))
            seen = {t.key for t in chosen}
            chosen.extend(t for t in cold if t.key not in seen and not is_functional_seed(t, functional_tracks, functional_artists))
            if not chosen:
                chosen = cold[:n]
    else:
        raw = p.seeds(n) or await taste_select.cold_seeds(p, n)
        music_only = [t for t in raw if not is_functional_seed(t, functional_tracks, functional_artists)]
        chosen = music_only if len(music_only) >= 3 else raw
    return group_seed_clusters(p, chosen[:n], total_size)


async def resolve_sp_artist_ids(seeds: Iterable[TasteTrack]) -> dict[str, str]:
    """Resolve `artist_key -> Spotify artist id` once per build for all seed artists."""
    out: dict[str, str] = {}
    need_search: list[tuple[str, str]] = []
    for t in seeds:
        ak = artist_key(t.artist)
        if not ak or ak in out:
            continue
        if t.track and t.track.artist_ref and t.track.artist_ref.startswith("sp:"):
            out[ak] = split_ref(t.track.artist_ref)[1]
        else:
            need_search.append((ak, t.artist))
    if not need_search or svc.spotify is None:
        return out
    sp = svc.spotify
    sem = asyncio.Semaphore(PLAYLIST_PARALLEL)

    async def lookup_one(ak: str, name: str) -> tuple[str, str | None]:
        async with sem:
            try:
                res = await sp.search(name, kinds=("artist",), limit=2)
            except (CatalogNotFound, *EXTERNAL_ERRORS, RuntimeError, ValueError, KeyError, TypeError) as e:
                log.debug("discover: spotify artist search failed for %s: %r", name, e)
                return ak, None
        want = normalize_artist(name)
        best = max(
            ((artist_sim(want, normalize_artist(a.name)), a.id) for a in res.artists if a.source == "sp"),
            key=lambda x: x[0],
            default=(0.0, None),
        )
        return ak, best[1] if best[0] >= 0.85 else None

    for ak, sp_id in await asyncio.gather(*(lookup_one(ak, name) for ak, name in need_search)):
        if sp_id:
            out[ak] = sp_id
    return out


def _is_this_is_seed_playlist(title: str, seed_keys: set[str]) -> bool:
    low = title.strip().casefold()
    if not low.startswith("this is "):
        return False
    subject = artist_key(low.removeprefix("this is ").strip())
    return bool(subject) and subject in seed_keys


async def _gather_candidate_playlists(
    clusters: list[SeedCluster],
    sp_ids: Mapping[str, str],
    skip_artist_keys: set[str],
) -> list[tuple[str, str, str]]:
    sp = svc.spotify
    if sp is None:
        return []
    sem = asyncio.Semaphore(PLAYLIST_PARALLEL)
    scores: dict[str, tuple[float, str, str]] = {}

    def offer(pid: str, title: str, cluster_id: str, weight: float) -> None:
        if not pid or is_functional_text(title) or _is_this_is_seed_playlist(title, skip_artist_keys):
            return
        prev = scores.get(pid)
        if prev is None:
            scores[pid] = (weight, title, cluster_id)
        else:
            scores[pid] = (prev[0] + weight, prev[1] or title, prev[2])

    async def from_artist(aid: str, cluster_id: str) -> None:
        async with sem:
            try:
                disc = await sp.artist_discovery(aid)
            except (CatalogNotFound, *EXTERNAL_ERRORS, RuntimeError, ValueError, KeyError, TypeError) as e:
                log.debug("discover: spotify artist_discovery failed for %s: %r", aid, e)
                return
        for pid, title in disc.discovered_playlists:
            offer(pid, title, cluster_id, 1.2)

    async def from_pair(query: str, cluster_id: str) -> None:
        async with sem:
            try:
                res = await sp.search(query, kinds=("playlist",), limit=4)
            except (CatalogNotFound, *EXTERNAL_ERRORS, RuntimeError, ValueError, KeyError, TypeError) as e:
                log.debug("discover: spotify playlist search failed for %s: %r", query, e)
                return
        for pl in res.playlists:
            offer(pl.id, pl.title, cluster_id, 1.0)

    tasks = []
    seen_aids: set[str] = set()
    for cl in clusters:
        cl_artists: list[str] = []
        for t in cl.seeds:
            ak = artist_key(t.artist)
            if ak in sp_ids and sp_ids[ak] not in seen_aids and len(seen_aids) < 10:
                seen_aids.add(sp_ids[ak])
                tasks.append(from_artist(sp_ids[ak], cl.cluster_id))
            if t.artist and t.artist not in cl_artists:
                cl_artists.append(t.artist)
        if len(cl_artists) >= 2:
            tasks.append(from_pair(f"{cl_artists[0]} {cl_artists[1]}", cl.cluster_id))
        elif len(cl_artists) == 1:
            tasks.append(from_pair(cl_artists[0], cl.cluster_id))

    if tasks:
        await asyncio.gather(*tasks)
    ranked = sorted(scores.items(), key=lambda item: (-item[1][0], item[0]))[:MAX_PLAYLISTS_PER_BUILD]
    return [(pid, title, cid) for pid, (_, title, cid) in ranked]


async def fetch_playlist_cooccurrence(
    p: Profile,
    clusters: list[SeedCluster],
    known_artists: set[str],
    sp_ids: Mapping[str, str],
    ctx: DiscoveryContext,
) -> list[CatalogTrack]:
    """Retrieve unfamiliar tracks co-occurring across human playlists with IDF size damping."""
    sp = svc.spotify
    if sp is None:
        raise DiscoveryOff("Spotify не подключён")
    seed_keys = {artist_key(t.artist) for cl in clusters for t in cl.seeds if t.artist}
    known_pool = known_artists | seed_keys
    playlists = await _gather_candidate_playlists(clusters, sp_ids, known_pool)
    if not playlists:
        return []
    sem = asyncio.Semaphore(PLAYLIST_PARALLEL)

    async def load_pl(pid: str, cid: str) -> tuple[str, str, int, list[CatalogTrack]]:
        async with sem:
            try:
                info, items, _ = await sp.playlist(pid, max_items=MAX_PLAYLIST_ITEMS)
            except (CatalogNotFound, *EXTERNAL_ERRORS, RuntimeError, ValueError, KeyError, TypeError) as e:
                log.debug("discover: spotify playlist %s read failed: %r", pid, e)
                return pid, cid, 0, []
        tracks = [t for t in items[:MAX_PLAYLIST_ITEMS] if isinstance(t, CatalogTrack)]
        return pid, cid, max(info.total_tracks or 0, len(tracks)), tracks

    fetched = await asyncio.gather(*(load_pl(pid, cid) for pid, _, cid in playlists))
    track_by_fp: dict[str, CatalogTrack] = {}
    track_pls: dict[str, set[str]] = defaultdict(set)
    artist_pls: dict[str, set[str]] = defaultdict(set)
    affinity: dict[str, float] = defaultdict(float)
    best_cluster: dict[str, tuple[float, str]] = {}

    for pid, cid, total_len, tracks in fetched:
        if not tracks:
            continue
        pl_artists = {artist_key(t.artist) for t in tracks if t.artist}
        overlap = len(pl_artists & known_pool)
        overlap_mult = 1.0 + 0.5 * min(overlap - 1, 4) if overlap >= 2 else 1.0
        size_damp = 1.0 / math.log2(max(total_len, 16))
        weight = size_damp * overlap_mult
        for t in tracks:
            ctx.record_metrics(artist_ref=t.artist_ref, artist_name=t.artist, plays=t.spotify_plays)
            ak = artist_key(t.artist)
            if (
                not ak
                or ak in known_pool
                or ak in p.disliked_artists
                or (t.spotify_plays is not None and t.spotify_plays > MAX_PLAYS)
                or slop_reason(t) is not None
            ):
                continue
            fp = fingerprint(t.artist, t.title)
            if not fp:
                continue
            track_by_fp.setdefault(fp, t)
            track_pls[fp].add(pid)
            artist_pls[ak].add(pid)
            affinity[fp] += weight
            prev_cl = best_cluster.get(fp)
            if prev_cl is None or weight > prev_cl[0]:
                best_cluster[fp] = (weight, cid)

    for fp, t in track_by_fp.items():
        ctx.playlist_co[fp] = ctx.playlist_co[t.ref] = len(track_pls[fp])
        ctx.playlist_affinity[fp] = ctx.playlist_affinity[t.ref] = affinity[fp]
        if fp in best_cluster:
            ctx.cand_clusters[fp] = ctx.cand_clusters[t.ref] = best_cluster[fp][1]

    ranked = sorted(
        track_by_fp.items(),
        key=lambda item: (
            -(len(track_pls[item[0]]) >= 2),
            -(affinity[item[0]] + 0.35 * max(0, len(artist_pls[artist_key(item[1].artist)]) - 1)),
            -(item[1].spotify_plays or 0),
            item[0],
        ),
    )
    return [t for _, t in ranked[:160]]


def _pick_signature_tracks(tracks: Sequence[CatalogTrack]) -> list[CatalogTrack]:
    out: list[CatalogTrack] = []
    for t in tracks[:3]:
        if slop_reason(t) is not None:
            continue
        if version_kind(split_version(t.title)[1]) in _SKIP_TOP_VERSIONS:
            continue
        out.append(t)
        if len(out) >= 2:
            break
    return out


async def _collect_hop1_neighbors(
    p: Profile,
    clusters: list[SeedCluster],
    sp_ids: Mapping[str, str],
    known_pool: set[str],
) -> tuple[dict[str, tuple[float, CatalogArtist | None, str, str]], bool]:
    sem = asyncio.Semaphore(SCENE_PARALLEL)
    neighbors: dict[str, tuple[float, CatalogArtist | None, str, str]] = {}
    any_source = False

    def offer(name: str, artist: CatalogArtist | None, cluster_id: str, weight: float) -> None:
        ak = artist_key(name)
        if not ak or ak in known_pool or ak in p.disliked_artists or is_functional_text(name):
            return
        prev = neighbors.get(ak)
        if prev is None:
            neighbors[ak] = (weight, artist, name, cluster_id)
        else:
            chosen_artist = prev[1] if (prev[1] and prev[1].source == "sp") else (artist or prev[1])
            neighbors[ak] = (prev[0] + weight, chosen_artist, prev[2], prev[3])

    async def sp_related(aid: str, cid: str) -> None:
        if svc.spotify is None:
            return
        async with sem:
            try:
                disc = await svc.spotify.artist_discovery(aid)
            except (CatalogNotFound, *EXTERNAL_ERRORS, RuntimeError, ValueError, KeyError, TypeError) as e:
                log.debug("discover: sp related failed for %s: %r", aid, e)
                return
        for a in disc.related_artists:
            offer(a.name, a, cid, 1.0)

    async def ym_related(ref: str, cid: str) -> None:
        if svc.yandex is None:
            return
        async with sem:
            try:
                rows = await svc.yandex.similar(split_ref(ref)[1])
            except (CatalogNotFound, *EXTERNAL_ERRORS, RuntimeError, ValueError, KeyError, TypeError) as e:
                log.debug("discover: ym similar failed for %s: %r", ref, e)
                return
        for a in rows:
            offer(a.name, a, cid, 0.9)

    async def lb_related(seed: TasteTrack, cid: str) -> None:
        async with sem:
            try:
                rows = await sources.listenbrainz_near_artists(seed.artist, limit=15, title=seed.title)
            except (sources.SourceDown, *EXTERNAL_ERRORS, RuntimeError, ValueError) as e:
                log.debug("discover: listenbrainz near failed for %s: %r", seed.artist, e)
                return
        for name, match in rows:
            offer(name, None, cid, 0.4 + 0.6 * max(0.0, min(1.0, match)))

    tasks = []
    seen_sp: set[str] = set()
    seen_ym: set[str] = set()
    seen_lb: set[str] = set()
    for cl in clusters:
        for t in cl.seeds:
            ak = artist_key(t.artist)
            if svc.spotify is not None and ak in sp_ids and sp_ids[ak] not in seen_sp and len(seen_sp) < 10:
                any_source = True
                seen_sp.add(sp_ids[ak])
                tasks.append(sp_related(sp_ids[ak], cl.cluster_id))
            if svc.yandex is not None and t.track and t.track.artist_ref and t.track.artist_ref.startswith("ym:"):
                if t.track.artist_ref not in seen_ym and len(seen_ym) < 6:
                    any_source = True
                    seen_ym.add(t.track.artist_ref)
                    tasks.append(ym_related(t.track.artist_ref, cl.cluster_id))
            if ak and ak not in seen_lb and len(seen_lb) < 6:
                any_source = True
                seen_lb.add(ak)
                tasks.append(lb_related(t, cl.cluster_id))

    if tasks:
        await asyncio.gather(*tasks)
    return neighbors, any_source


async def fetch_scene_2hop(
    p: Profile,
    clusters: list[SeedCluster],
    known_artists: set[str],
    sp_ids: Mapping[str, str],
    ctx: DiscoveryContext,
) -> list[CatalogTrack]:
    """1-hop and 2-hop artist neighborhood walk across Spotify, Yandex, and ListenBrainz Labs."""
    seed_keys = {artist_key(t.artist) for cl in clusters for t in cl.seeds if t.artist}
    known_pool = known_artists | seed_keys
    neighbors, any_source = await _collect_hop1_neighbors(p, clusters, sp_ids, known_pool)
    if not any_source:
        raise DiscoveryOff("Нет источников сцены")
    if not neighbors:
        return []

    sem = asyncio.Semaphore(SCENE_PARALLEL)
    if svc.spotify is not None:
        sp = svc.spotify
        hop1_sp = sorted(
            ((w, art, cid) for _, (w, art, _, cid) in neighbors.items() if art is not None and art.source == "sp"),
            key=lambda x: -x[0],
        )[:6]

        async def walk_hop2(aid: str, cid: str) -> list[tuple[CatalogArtist, str]]:
            async with sem:
                try:
                    disc = await sp.artist_discovery(aid)
                except (CatalogNotFound, *EXTERNAL_ERRORS, RuntimeError, ValueError, KeyError, TypeError) as e:
                    log.debug("discover: sp 2-hop failed for %s: %r", aid, e)
                    return []
            return [(a, cid) for a in disc.related_artists[:8]]

        for batch in await asyncio.gather(*(walk_hop2(art.id, cid) for _, art, cid in hop1_sp)):
            for a, cid in batch:
                ak = artist_key(a.name)
                if not ak or ak in known_pool or ak in p.disliked_artists or is_functional_text(a.name):
                    continue
                prev = neighbors.get(ak)
                if prev is None:
                    neighbors[ak] = (0.7, a, a.name, cid)
                else:
                    chosen_artist = prev[1] if (prev[1] and prev[1].source == "sp") else a
                    neighbors[ak] = (prev[0] + 0.7, chosen_artist, prev[2], prev[3])

    by_cluster: dict[str, list[tuple[float, CatalogArtist | None, str, str]]] = defaultdict(list)
    for row in neighbors.values():
        by_cluster[row[3]].append(row)
    for rows in by_cluster.values():
        rows.sort(key=lambda x: -x[0])

    selected: list[tuple[CatalogArtist | None, str, str]] = []
    cluster_ids = [cl.cluster_id for cl in clusters if cl.cluster_id in by_cluster] or list(by_cluster)
    idx = 0
    while len(selected) < MAX_SCENE_ARTISTS:
        progressed = False
        for cid in cluster_ids:
            rows = by_cluster[cid]
            if idx < len(rows) and len(selected) < MAX_SCENE_ARTISTS:
                _, art, name, row_cid = rows[idx]
                selected.append((art, name, row_cid))
                progressed = True
        if not progressed:
            break
        idx += 1

    async def load_tracks(art: CatalogArtist | None, name: str, cid: str) -> tuple[str, list[CatalogTrack]]:
        page = None
        async with sem:
            try:
                if art is not None and art.source == "sp" and svc.spotify is not None:
                    page = await svc.spotify.artist_page(art.id)
                elif art is not None:
                    page = await lookup.artist_page([art.ref])
                elif svc.spotify is not None:
                    res = await svc.spotify.search(name, kinds=("artist",), limit=2)
                    want = normalize_artist(name)
                    match = max(
                        ((artist_sim(want, normalize_artist(a.name)), a) for a in res.artists if a.source == "sp"),
                        key=lambda x: x[0],
                        default=(0.0, None),
                    )
                    if match[1] is not None and match[0] >= 0.85:
                        page = await svc.spotify.artist_page(match[1].id)
            except (CatalogNotFound, *EXTERNAL_ERRORS, RuntimeError, ValueError, KeyError, TypeError) as e:
                log.debug("discover: scene artist page failed for %s: %r", name, e)
                return cid, []
        if page is None:
            return cid, []
        listeners = page.artist.monthly_listeners if page.artist.monthly_listeners is not None else page.artist.nb_fans
        ctx.record_metrics(artist_ref=page.artist.ref, artist_name=page.artist.name, listeners=listeners)
        tracks = _pick_signature_tracks(page.top_tracks)
        for t in tracks:
            ctx.record_metrics(artist_ref=t.artist_ref or page.artist.ref, artist_name=t.artist,
                               listeners=listeners, plays=t.spotify_plays)
            fp = fingerprint(t.artist, t.title)
            ctx.cand_clusters.setdefault(t.ref, cid)
            if fp:
                ctx.cand_clusters.setdefault(fp, cid)
        return cid, tracks

    pages = await asyncio.gather(*(load_tracks(art, name, cid) for art, name, cid in selected))
    shelves = [tracks for _, tracks in pages if tracks]
    return sources.interleave(shelves)


def select_with_quotas(
    pool: list[Cand],
    size: int,
    clusters: Sequence[SeedCluster],
    cand_clusters: Mapping[str, str],
    *,
    max_per_artist: int = 1,
) -> list[Cand]:
    """Select up to `size` tracks with 1 track/artist and proportional cluster quotas (with overflow fallback)."""
    if not pool or size <= 0:
        return []
    quota_by_id = {cl.cluster_id: cl.quota for cl in clusters}
    if not quota_by_id:
        out: list[Cand] = []
        seen_artists: Counter[str] = Counter()
        for c in pool:
            if seen_artists[c.artist] >= max_per_artist:
                continue
            seen_artists[c.artist] += 1
            out.append(c)
            if len(out) >= size:
                break
        return out

    taken: list[Cand] = []
    used_refs: set[str] = set()
    artist_counts: Counter[str] = Counter()
    cluster_counts: Counter[str] = Counter()

    for c in pool:
        if len(taken) >= size:
            break
        if artist_counts[c.artist] >= max_per_artist:
            continue
        cid = cand_clusters.get(c.track.ref) or cand_clusters.get(fingerprint(c.track.artist, c.track.title))
        if cid is None or cid not in quota_by_id or cluster_counts[cid] >= quota_by_id[cid]:
            continue
        taken.append(c)
        used_refs.add(c.track.ref)
        artist_counts[c.artist] += 1
        cluster_counts[cid] += 1

    if len(taken) < size:
        for c in pool:
            if len(taken) >= size:
                break
            if c.track.ref in used_refs or artist_counts[c.artist] >= max_per_artist:
                continue
            taken.append(c)
            used_refs.add(c.track.ref)
            artist_counts[c.artist] += 1

    return taken
