"""Shared context-conditioned candidate generation and multi-facet audio scoring.

Used by playlist bottom recommendations (`app.mixes.playlist_recs`), Smart Shuffle (`app.mixes.smart`),
and multi-seed continuous autoplay (`app.mixes.wave`).
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Sequence

from sqlalchemy import select

from app.catalog.models import CatalogTrack, split_ref
from app.db import session_scope
from app.mixes import build, candidates, embedder, sources
from app.mixes.resolve import library_track
from app.mixes.taste import Profile, TasteTrack
from app.models.library import Track, TrackFile
from app.services import svc

log = logging.getLogger(__name__)

LIBRARY_NN_LIMIT = 50
CONTEXT_SEEDS_MAX = 200


async def _artist_radio(artist_ref: str) -> list[CatalogTrack]:
    if svc.deezer is None:
        raise build.Off("Deezer")
    return await svc.deezer.get_artist_radio(split_ref(artist_ref)[1])


async def _resolve_library_keys(keys: list[str]) -> list[CatalogTrack]:
    """Turn `nd:<song_id>` embedder keys into `CatalogTrack`s in the same ranked order."""
    song_ids = [k[3:] for k in keys if k.startswith("nd:") and len(k) > 3]
    if not song_ids:
        return []
    async with session_scope() as s:
        rows = (await s.execute(
            select(TrackFile.nd_song_id, Track)
            .join(Track, Track.id == TrackFile.track_id)
            .where(TrackFile.main, TrackFile.nd_song_id.in_(song_ids))
        )).all()
    by_nd = {nd: t for nd, t in rows if nd}
    return [library_track(by_nd[sid]) for sid in song_ids if sid in by_nd]


async def library_audio_nn(
    seed_keys: Sequence[str],
    *,
    negative_keys: Sequence[str] = (),
    exclude_keys: set[str] | None = None,
    limit: int = LIBRARY_NN_LIMIT,
) -> tuple[list[CatalogTrack], embedder.GeometryProfile | None]:
    """Build multi-facet v2 audio profile from `seed_keys` and retrieve nearest library tracks.

    Returns `(tracks, geometry_profile)` — empty list and `None` when embedder is off/down or no vectors exist.
    """
    if not seed_keys or not embedder.configured():
        return [], None
    positives = dict.fromkeys(list(dict.fromkeys(seed_keys))[:CONTEXT_SEEDS_MAX], 1.0)
    negatives = list(dict.fromkeys(negative_keys))[:CONTEXT_SEEDS_MAX]
    excluded = list(dict.fromkeys([*positives, *(exclude_keys or ())]))
    for attempt in range(2):
        try:
            async with embedder.EmbedderClient() as client:
                geom = await client.profile_v2(positives, negatives)
                if not geom.facets:
                    return [], geom
                found = await client.nearest_v2(geom, limit=limit, prefix="nd:", exclude=excluded)
            tracks = await _resolve_library_keys([r.key for r in found.results])
            return tracks, geom
        except embedder.EmbedderSpaceExpired:
            if attempt:
                break
        except embedder.EmbedderDown as e:
            log.debug("context_seed: embedder unavailable for library_audio_nn: %r", e)
            break
    return [], None


async def context_similarity(
    seed_keys: Sequence[str],
    candidate_keys: Sequence[str],
    *,
    negative_keys: Sequence[str] = (),
    geometry: embedder.GeometryProfile | None = None,
) -> tuple[dict[str, float], set[str], embedder.GeometryProfile | None]:
    """Score `candidate_keys` against the multi-facet v2 audio profile of `seed_keys`.

    Falls back cleanly to single-center `/similarity` when v2 facets cannot be formed (e.g. older embedder).
    Returns `(scores, missing_keys, geometry_profile)`.
    """
    wanted = list(dict.fromkeys(candidate_keys))
    if not wanted or not seed_keys or not embedder.configured():
        return {}, set(wanted), geometry
    positives = dict.fromkeys(list(dict.fromkeys(seed_keys))[:CONTEXT_SEEDS_MAX], 1.0)
    negatives = list(dict.fromkeys(negative_keys))[:CONTEXT_SEEDS_MAX]
    geom = geometry
    for attempt in range(2):
        try:
            async with embedder.EmbedderClient() as client:
                if geom is None:
                    geom = await client.profile_v2(positives, negatives)
                if not geom.facets:
                    return {}, set(wanted), geom
                sim = await client.similarity_v2(wanted, geom)
                return sim.scores, set(sim.missing), geom
        except embedder.EmbedderSpaceExpired:
            geom = None
            if attempt:
                break
        except embedder.EmbedderDown as e:
            log.debug("context_seed: v2 similarity unavailable, trying v1 fallback: %r", e)
            break
    try:
        async with embedder.EmbedderClient() as client:
            sim_v1 = await client.similarity(wanted, positives)
            return sim_v1.scores, sim_v1.missing, None
    except embedder.EmbedderDown as e:
        log.debug("context_seed: v1 similarity unavailable: %r", e)
        return {}, set(wanted), None


def context_generators(
    p: Profile,
    seeds: list[TasteTrack],
    *,
    seed_keys: Sequence[str] = (),
    negative_keys: Sequence[str] = (),
    exclude_keys: set[str] | None = None,
    include_stash: bool = True,
) -> dict[str, build.Gen]:
    """External radios + local `library_audio_nn` for a playlist or multi-seed playback context."""
    all_gens = build.generators(p, seeds)
    keys = ("ytm_radio", "lastfm_similar", "yandex_similar", "stash") if include_stash else (
        "ytm_radio", "lastfm_similar", "yandex_similar",
    )
    out: dict[str, build.Gen] = {k: all_gens[k] for k in keys if k in all_gens}

    names: dict[str, int] = {}
    for t in seeds:
        if t.artist:
            names[t.artist] = names.get(t.artist, 0) + 1
    top_artists = [a for a, _ in sorted(names.items(), key=lambda x: -x[1])][:2]

    async def deezer_radio() -> list[CatalogTrack]:
        if svc.deezer is None:
            raise build.Off("Deezer")
        refs = [r for r in [await build.artist_by_name(a) for a in top_artists] if r]
        lists = await asyncio.gather(*(_artist_radio(r) for r in refs))
        return sources.interleave(list(lists))

    if top_artists:
        out["deezer_radio"] = deezer_radio

    if seed_keys and embedder.configured():
        seed_list = list(seed_keys)
        neg_list = list(negative_keys)
        excl = set(exclude_keys or ())

        async def lib_nn() -> list[CatalogTrack]:
            tracks, _ = await library_audio_nn(seed_list, negative_keys=neg_list, exclude_keys=excl)
            return tracks

        out["library_audio_nn"] = lib_nn

    return out


def mmr_select(
    cands: list[candidates.Cand],
    scores: dict[str, float],
    vectors: dict[str, list[float]],
    *,
    limit: int,
    max_per_artist: int = 2,
    mmr_lambda: float = 0.78,
    prior_vecs: Sequence[Sequence[float]] = (),
) -> list[candidates.Cand]:
    """Greedy Maximal Marginal Relevance selection balancing relevance and sonic/artist diversity."""
    remaining = sorted(cands, key=lambda c: -scores.get(c.track.ref, c.score))
    selected: list[candidates.Cand] = []
    selected_vecs: list[Sequence[float]] = [v for v in prior_vecs if v]
    per_artist: dict[str, int] = {}

    while remaining and len(selected) < limit:
        best_idx: int | None = None
        best_val = float("-inf")
        for idx, c in enumerate(remaining):
            if per_artist.get(c.artist, 0) >= max_per_artist:
                continue
            rel = scores.get(c.track.ref, c.score)
            vec = vectors.get(c.key)
            if vec and selected_vecs:
                redundancy = max(max(0.0, build._cos(vec, sv)) for sv in selected_vecs)
                val = mmr_lambda * rel - (1.0 - mmr_lambda) * redundancy * 2.0
            elif selected_vecs:
                val = mmr_lambda * rel
            else:
                val = rel
            if val > best_val:
                best_val = val
                best_idx = idx
        if best_idx is None:
            break
        chosen = remaining.pop(best_idx)
        selected.append(chosen)
        per_artist[chosen.artist] = per_artist.get(chosen.artist, 0) + 1
        if (v := vectors.get(chosen.key)) is not None:
            selected_vecs.append(v)

    return selected
