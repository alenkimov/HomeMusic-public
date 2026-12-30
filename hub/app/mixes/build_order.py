"""Scoring, selection by mode shares, and sonic ordering of «Микс дня» and «Моя волна» candidates."""

from __future__ import annotations

import math
from collections.abc import Callable, Sequence

from app.catalog.models import CATALOGS
from app.matching.normalize import fingerprint
from app.mixes.candidates import Cand
from app.mixes.taste import Profile
from app.mixes.taste_math import V2Profile

MODES = {"normal": 0.4, "favorites": 0.8, "discover": 0.1, "popular": 0.3}
SIM_WEIGHT, POP_WEIGHT, ARTIST_PENALTY = 1.5, 0.2, 0.3
UNSCORED_SIM_PENALTY = -0.08
ORDER_LOOKAHEAD = 4


def popularity(rank: int | None, spotify_plays: int | None = None) -> float:
    if rank:
        return min(1.0, math.log10(rank + 1) / 6)
    if spotify_plays and spotify_plays > 0:
        return min(1.0, math.log10(spotify_plays + 1) / 8.0)
    return 0.0


def score_parts(c: Cand, weights: dict[str, float], profile: Profile | None = None) -> dict[str, float | None]:
    """The score and what it is made of: generator positions, sonic closeness, popularity, and v2 negative penalties."""
    gens = sum(weights.get(g, 0.5) / math.log2(pos + 2) for g, pos in c.gens.items())
    pop = POP_WEIGHT * popularity(c.track.rank, c.track.spotify_plays)
    if isinstance(profile, V2Profile):
        t = profile.find(ref=c.track.ref, nd_song_id=c.nd_song_id, fp=fingerprint(c.track.artist, c.track.title))
        track_penalty = 0.5 * max(t.score, -4.0) if t and t.score < 0 else 0.0
        artist_score = profile.artists.get(c.artist, 0.0)
        artist_penalty = 0.3 * max(artist_score, -3.0) if artist_score < 0 else 0.0
        if c.sim is not None:
            sound = SIM_WEIGHT * profile.maturity * c.sim
        elif profile.geometry is not None:
            sound = SIM_WEIGHT * profile.maturity * UNSCORED_SIM_PENALTY
            pop = 0.0
        else:
            sound = 0.0
        total = gens + sound + pop + track_penalty + artist_penalty
        maturity: float | None = profile.maturity
    else:
        track_penalty = artist_penalty = 0.0
        sound = SIM_WEIGHT * (c.sim or 0.0)
        total = gens + sound + pop
        maturity = None
    return {
        "generators": gens,
        "sound": sound,
        "popularity": pop,
        "track_penalty": track_penalty,
        "artist_penalty": artist_penalty,
        "maturity": maturity,
        "total": total,
    }


def score(c: Cand, weights: dict[str, float], profile: Profile | None = None) -> float:
    total = score_parts(c, weights, profile)["total"]
    return float(total or 0.0)


def known_of(c: Cand, p: Profile) -> dict[str, str | float | bool | None] | None:
    """What the profile knew of a candidate when the mix was built (`None` for an unknown track)."""
    t = c.track
    known = p.find(
        ref=t.ref if t.source in CATALOGS else None,
        nd_song_id=c.nd_song_id,
        fp=fingerprint(t.artist, t.title),
    )
    if known is None:
        return None
    v2 = isinstance(p, V2Profile)
    return {
        "key": known.key,
        "s": known.score,
        "positive": known.positive_raw if v2 else None,
        "negative": known.negative if v2 else None,
        "artist_score": p.artists.get(c.artist),
        "familiar": known.familiar if v2 else True,
    }


def _take(
    pool: list[Cand],
    n: int,
    per_artist: dict[str, int],
    cap: int,
    score_fn: Callable[[Cand], float] | None = None,
) -> list[Cand]:
    """Best first; an artist's next song is worth less, never more than `cap` of an artist."""
    base = score_fn or (lambda c: c.score)
    out: list[Cand] = []
    while len(out) < n:
        best, best_v = None, -math.inf
        for c in pool:
            s = base(c)
            if s <= best_v:
                break
            k = per_artist.get(c.artist, 0)
            if k >= cap:
                continue
            v = s - ARTIST_PENALTY * k
            if v > best_v:
                best, best_v = c, v
        if best is None:
            break
        pool.remove(best)
        per_artist[best.artist] = per_artist.get(best.artist, 0) + 1
        out.append(best)
    return out


def select_songs(
    cands: list[Cand],
    mode: str,
    size: int,
    reserve: int,
    cap: int,
    *,
    geometry_active: bool = False,
) -> tuple[list[Cand], list[Cand]]:
    """The mix's songs by the mode's shares (a pool that runs short is made up by the other) and the reserve."""
    def _pop(c: Cand) -> float:
        return 0.0 if (geometry_active and c.sim is None) else 0.6 * popularity(c.track.rank, c.track.spotify_plays)

    score_fn = (lambda c: c.score + _pop(c)) if mode == "popular" else (lambda c: c.score)
    fam = sorted((c for c in cands if c.familiar), key=lambda c: -score_fn(c))
    new = sorted((c for c in cands if not c.familiar), key=lambda c: -score_fn(c))
    n_fam = round(size * MODES.get(mode, MODES["normal"]))
    per: dict[str, int] = {}
    a_fam = _take(fam, n_fam, per, cap, score_fn)
    a_new = _take(new, size - len(a_fam), per, cap, score_fn)
    a_fam += _take(fam, size - len(a_fam) - len(a_new), per, cap, score_fn)
    r_fam = _take(fam, round(reserve * MODES.get(mode, MODES["normal"])), per, cap, score_fn)
    r_new = _take(new, reserve - len(r_fam), per, cap, score_fn)
    r_fam += _take(fam, reserve - len(r_fam) - len(r_new), per, cap, score_fn)
    return a_fam + a_new, sorted(r_fam + r_new, key=lambda c: -score_fn(c))


def _cos(a: Sequence[float] | None, b: Sequence[float] | None) -> float:
    if not a or not b:
        return 0.0
    if len(a) == len(b):
        return math.sumprod(a, b)
    n = min(len(a), len(b))
    return math.sumprod(a[:n], b[:n])


def order(songs: list[Cand], vectors: dict[str, list[float]]) -> list[Cand]:
    """A strong familiar song first; shares interleaved evenly; closest by sound among top lookahead."""
    fam = sorted((c for c in songs if c.familiar), key=lambda c: -c.score)
    new = sorted((c for c in songs if not c.familiar), key=lambda c: -c.score)
    out: list[Cand] = []
    share = len(fam) / len(songs) if songs else 0
    placed = 0
    while fam or new:
        want_fam = not out or placed + 1 <= share * (len(out) + 1) + 0.5
        pool = fam if (want_fam and fam) or not new else new
        prev = out[-1] if out else None
        window = pool[:ORDER_LOOKAHEAD]
        fresh = [c for c in window if prev is None or c.artist != prev.artist] or window
        if prev is not None and vectors.get(prev.key):
            pick = max(fresh, key=lambda c: _cos(vectors.get(c.key), vectors.get(prev.key)) + 0.01 * -fresh.index(c))
        else:
            pick = fresh[0]
        pool.remove(pick)
        out.append(pick)
        placed += pick.familiar
    return out
