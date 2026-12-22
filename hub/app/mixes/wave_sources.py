"""«Моя волна»: where its candidates come from — the generators of «Микс дня», a seed's radios."""

from __future__ import annotations

import random
from typing import Any

from app.catalog.models import CatalogTrack, split_ref
from app.config import get_settings
from app.mixes import build, context_seed, embedder, sources
from app.mixes.taste import Profile, TasteTrack
from app.mixes.taste_math import V2Profile
from app.mixes.wave_state import ARTIST_SONGS, REFILL_SEEDS, State
from app.services import svc


def taste_of(t: CatalogTrack) -> TasteTrack:
    return TasteTrack(key=t.ref, ref=t.ref, artist=t.artist, title=t.title, duration_s=t.duration_s, track=t)


async def artist_radio(artist_ref: str) -> list[CatalogTrack]:
    if svc.deezer is None:
        raise build.Off("Deezer")
    return await svc.deezer.get_artist_radio(split_ref(artist_ref)[1])


async def radio_of(t: CatalogTrack) -> list[CatalogTrack]:
    """YouTube Music's radio of a track the user liked or played to its end in this session."""
    return await build._by_seeds([taste_of(t)], lambda x: sources.ytm_radio(x.artist, x.title), "ytm")


def generators(p: Profile, seed: CatalogTrack | None, seed_artist: dict[str, Any] | None,
               seeds: list[TasteTrack]) -> dict[str, build.Gen]:
    """The sources of a new session's pool: the seed's radios, or the mix's generators for the profile."""
    if seed is not None:
        gens = build.generators(p, [taste_of(seed)])
        out = {k: gens[k] for k in ("ytm_radio", "lastfm_similar", "yandex_similar")}
        if seed.artist_ref and seed.artist_ref.startswith("dz:"):
            out["deezer_radio"] = lambda: artist_radio(seed.artist_ref or "")
        return out
    if seed_artist is not None:
        ref = seed_artist.get("ref")
        songs: list[CatalogTrack] = list(seed_artist.get("songs") or [])
        deezer = bool(ref and ref.startswith("dz:") and svc.deezer is not None)

        async def top() -> list[CatalogTrack]:
            if deezer:
                return await svc.deezer.get_artist_top(split_ref(ref)[1], limit=10)
            return songs[:10]

        async def own() -> list[CatalogTrack]:
            return random.sample(songs, len(songs))

        async def radios() -> list[CatalogTrack]:
            tracks = (await top())[:2] if deezer else random.sample(songs, min(2, len(songs)))
            return await build._by_seeds([taste_of(t) for t in tracks],
                                         lambda x: sources.ytm_radio(x.artist, x.title), "ytm")

        out = {"deezer_radio": lambda: artist_radio(ref), "favorites": top} if deezer else {}
        if songs:
            out[ARTIST_SONGS] = own
        return {**out, "ytm_radio": radios}
    out = build.generators(p, seeds)
    if seeds and embedder.configured():
        seed_keys = [t.key for t in seeds if t.key]
        if seed_keys:
            neg_keys = sorted(p.negative_keys())[:50] if isinstance(p, V2Profile) else []
            excl = set(seed_keys)

            async def lib_nn() -> list[CatalogTrack]:
                tracks, _ = await context_seed.library_audio_nn(
                    seed_keys, negative_keys=neg_keys, exclude_keys=excl,
                )
                return tracks

            out["library_audio_nn"] = lib_nn
    return out


def refill_generators(p: Profile, st: State) -> dict[str, build.Gen]:
    """More of the pool: the radios of the next profile seeds the session has not used (round and round)."""
    cfg = get_settings().cfg.mixes
    pool = [t for t in p.seeds(cfg.seeds * 4) if t.key not in st.seeds_used]
    if not pool:
        st.seeds_used.clear()
        pool = p.seeds(cfg.seeds * 4)
    seeds = pool[:REFILL_SEEDS]
    st.seeds_used += [t.key for t in seeds]
    if not seeds:
        return {}
    gens = build.generators(p, seeds)
    return {k: gens[k] for k in ("ytm_radio", "lastfm_similar")}
