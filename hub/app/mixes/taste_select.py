"""V2 consumer helpers: bounded geometry operations and deterministic facet-aware seed selection."""
from __future__ import annotations

import asyncio
import logging
from collections import Counter
from dataclasses import replace

from sqlalchemy import select

from app.catalog import lookup
from app.catalog.models import CATALOGS
from app.catalog.registry import library_track
from app.db import session_scope
from app.library import artists
from app.mixes import embedder, taste_build
from app.mixes.sources import interleave
from app.mixes.taste import Profile, TasteTrack, artist_key
from app.mixes.taste_math import V2Profile, select_profile_seeds
from app.models.artists import TrackArtist
from app.models.library import Track

log = logging.getLogger(__name__)


def source_weights(p: V2Profile):
    # The geometry service has a 5000-item limit. Bound source inputs deterministically.
    positive = dict(sorted(p.positive_weights().items(), key=lambda x: (-x[1], x[0]))[:5000])
    return positive, sorted(p.negative_keys())[:5000]


async def prepare(p: V2Profile) -> None:
    p.geometry = None
    if not embedder.configured():
        return
    try:
        async with embedder.EmbedderClient() as client:
            p.geometry = await client.profile_v2(*source_weights(p))
    except embedder.EmbedderDown as e:
        log.debug("taste_select: embedder unavailable for profile_v2: %r", e)


async def geometry_scores(p: V2Profile, candidates, extra_keys=()):
    """One operation, one mean. Any stale batch discards every old coordinate, then retries once."""
    for c in candidates:
        c.sim = None
    p.geometry = None
    if not embedder.configured():
        return {}
    positive, negative = source_weights(p)
    keys = list(dict.fromkeys([*(c.key for c in candidates), *extra_keys]))
    for attempt in range(2):
        try:
            async with embedder.EmbedderClient() as client:
                geometry = await client.profile_v2(positive, negative)
                similarity = await client.similarity_v2([c.key for c in candidates], geometry)
                vectors = await client.vectors_v2(keys, geometry)
            # Publish only after every batch succeeds, never partial results from a stale space.
            p.geometry = geometry
            for c in candidates:
                c.sim = similarity.scores.get(c.key)
            return vectors.vectors
        except embedder.EmbedderSpaceExpired:
            if attempt:
                break
        except embedder.EmbedderDown:
            break
    return {}


async def enrich_selected(p: V2Profile, selected: list[TasteTrack]) -> list[TasteTrack]:
    need = [t.ref for t in selected if t.ref and (not t.artist or not t.title)]
    info = await taste_build.catalog_info(need) if need else {}
    out, counts = [], Counter()
    for t in selected:
        if t.ref and (ct := info.get(t.ref)):
            t.track, t.artist, t.title, t.duration_s = ct, ct.artist, ct.title, ct.duration_s
            p.artist_names[artist_key(t.artist)] = t.artist
        if t.artist and t.title and counts[artist_key(t.artist)] < 2 and not p.disliked(
                ref=t.ref, nd_song_id=t.nd_song_id, artist=t.artist,
                artist_ref=t.track.artist_ref if t.track else None):
            counts[artist_key(t.artist)] += 1
            out.append(t)
    return out


async def seeds(p: V2Profile, n: int) -> list[TasteTrack]:

    n = min(8, max(0, n))
    reserve = round((1 - p.maturity) * n)
    selected = select_profile_seeds(p, n)
    # Only actually selected profile objects may trigger catalog enrichment.
    selected = await enrich_selected(p, selected)
    artists = list(p.picked_artists)
    if not p.has_recent_positive:
        # A typed own artist-like is an explicit saved fallback, just like an own
        # album's locally known songs. No track score/like is fabricated for it.
        artists += [{"ref": state.ref, "name": (state.data or {}).get("name", "")}
                    for state in sorted(p.favorite_states.values(), key=lambda x: (x.target_type, x.key))
                    if state.target_type == "artist" and state.liked and state.ref and state.ref.partition(":")[0] in CATALOGS]
    artists = list({a["ref"]: a for a in artists if a.get("ref")}.values())[:n]
    cold = await cold_seeds(replace(p, picked_artists=artists), n) if artists else []
    out, seen, counts = [], set(), Counter()

    def append(t):
        a = artist_key(t.artist)
        if t.key not in seen and counts[a] < 2 and not p.disliked(ref=t.ref, nd_song_id=t.nd_song_id,
                artist=t.artist, artist_ref=t.track.artist_ref if t.track else None):
            seen.add(t.key)
            counts[a] += 1
            out.append(t)

    for t in cold:
        if len(out) < reserve:
            append(t)
    for t in selected:
        if len(out) < n:
            append(t)
    for t in cold:
        if len(out) < n:
            append(t)
    return out


async def cold_seeds(p: Profile, n: int) -> list[TasteTrack]:
    """A new user: the top tracks of the artists picked on «Что вы слушаете?»."""
    if not p.picked_artists:
        return []

    refs = [a["ref"] for a in p.picked_artists if a.get("ref")]
    async with session_scope() as s:
        theirs = [(await artists.whole(s, ref))[0] for ref in refs]
    pages = await asyncio.gather(*(lookup.artist_page(group) for group in theirs))
    shelves = []
    async with session_scope() as s:
        for ref, page in zip(refs, pages, strict=True):
            if page and page.top_tracks:
                shelves.append(page.top_tracks[:2])
                continue
            if artist := await artists.by_ref(s, ref):
                local = await s.scalars(select(Track).join(TrackArtist).where(
                    TrackArtist.artist_id == artist.id, Track.path.is_not(None), Track.personal_only.is_(False),
                ).order_by(Track.id.desc()).limit(2))
                shelves.append([library_track(track) for track in local])
    tracks = interleave(shelves)
    return [TasteTrack(key=t.ref, ref=t.ref, artist=t.artist, title=t.title, duration_s=t.duration_s, track=t)
            for t in tracks][:n]
