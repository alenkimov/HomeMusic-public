"""Track resolution, tag-taxonomy normalization, and scoring helpers for ShareSheet friend suggestions."""

from __future__ import annotations

import math

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app import tag_taxonomy
from app.library import tracks
from app.matching.normalize import fingerprint
from app.models.library import Track, TrackFile


async def resolve_share_track(
    s: AsyncSession,
    *,
    track_id: int | None = None,
    nd_song_id: str | None = None,
    ref: str | None = None,
    artist: str | None = None,
    title: str | None = None,
) -> Track | None:
    """Resolve a shared track from Hub id, Navidrome song id, catalog/alias ref, or artist+title fingerprint."""
    if track_id is not None:
        if (found := await s.get(Track, track_id)) is not None:
            return found
    if nd_song_id:
        found = (await s.execute(
            select(Track)
            .join(TrackFile, TrackFile.track_id == Track.id)
            .where(TrackFile.nd_song_id == nd_song_id)
            .order_by(TrackFile.main.desc(), TrackFile.id.desc())
            .limit(1)
        )).scalar_one_or_none()
        if found is not None:
            return found
    if ref:
        if (found := await tracks.by_ref(s, ref)) is not None:
            return found
    if artist and title:
        fp = fingerprint(artist, title)
        if fp:
            return (await s.execute(
                select(Track)
                .outerjoin(TrackFile, (TrackFile.track_id == Track.id) & TrackFile.main)
                .where(Track.fingerprint == fp)
                .order_by(TrackFile.id.is_not(None).desc(), Track.id.desc())
                .limit(1)
            )).scalar_one_or_none()
    return None


def map_track_genre_fallback(raw_genre: str | None) -> tuple[set[str], set[str]]:
    """Map raw ID3/catalog `Track.genre` through the canonical taxonomy in addition to its raw key."""
    genres: set[str] = set()
    moods: set[str] = set()
    clean = (raw_genre or "").strip()
    if not clean:
        return genres, moods
    genres.add(f"genre:{clean.casefold()}")
    for grp, cname in tag_taxonomy.resolve_static(clean):
        key = f"{grp}:{cname.casefold()}"
        if grp == "genre":
            genres.add(key)
        else:
            moods.add(key)
    return genres, moods


def score_may_like(
    artist_weights: dict[int, float],
    vibe_weights: dict[str, float],
    *,
    track_aids: set[int],
    track_genres: set[str],
    track_moods: set[str],
    compat_pct: int | None,
) -> int:
    """Compute 0..98 track-specific fit percentage for «Понравится» recommendations."""
    max_aw = max(artist_weights.values(), default=0.0)
    artist_w = max((artist_weights.get(aid, 0.0) for aid in track_aids), default=0.0) if track_aids else 0.0
    if artist_w > 0.0:
        abs_artist = 1.0 - math.exp(-artist_w / 4.5)
        rel_artist = (artist_w / max_aw) ** 0.45 if max_aw > 0.0 else 0.0
        artist_aff = max(abs_artist, rel_artist)
    else:
        artist_aff = 0.0

    max_gw = max((w for k, w in vibe_weights.items() if k.startswith("genre:")), default=0.0)
    max_mw = max((w for k, w in vibe_weights.items() if k.startswith(("mood:", "context:"))), default=0.0)
    best_gw = max((vibe_weights.get(gk, 0.0) for gk in track_genres), default=0.0) if track_genres else 0.0
    if best_gw > 0.0:
        rel_genre = (best_gw / max_gw) ** 0.65 if max_gw > 0.0 else 0.0
        abs_genre = (1.0 - math.exp(-best_gw / 25.0)) * 0.85
        genre_aff = min(1.0, max(rel_genre, abs_genre))
    else:
        genre_aff = 0.0

    m_weights = sorted((vibe_weights.get(mk, 0.0) for mk in track_moods), reverse=True)[:2] if track_moods else []
    avg_mw = (sum(m_weights) / len(m_weights)) if m_weights else 0.0
    mood_aff = min(1.0, (avg_mw / max_mw) ** 0.7) if (avg_mw > 0.0 and max_mw > 0.0) else 0.0

    if artist_w > 0.0:
        compat_val = 50 if compat_pct is None else compat_pct
        fit = 0.66 * artist_aff + 0.22 * max(genre_aff, mood_aff * 0.75) + 0.12 * (compat_val / 100.0)
    elif track_genres:
        if genre_aff < 0.28:
            return 0
        compat_val = 45 if compat_pct is None else compat_pct
        fit = 0.58 * genre_aff + 0.27 * mood_aff + 0.15 * (compat_val / 100.0)
    elif track_moods:
        compat_val = 0 if compat_pct is None else compat_pct
        if mood_aff < 0.50 or compat_val < 45:
            return 0
        fit = 0.60 * mood_aff + 0.40 * (compat_val / 100.0)
    else:
        return 0

    return min(98, round(fit * 100))
