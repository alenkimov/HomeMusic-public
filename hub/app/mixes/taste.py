"""The taste profile of a user: what they listen to, like, download and dislike.

- Weights (M4, 2026-10-23): own ♥ +1, played to the end +2, skipped before 30 s −1, «Не нравится» −5; a skip after
  30 s — up to +2 by how much of the rest was heard, rising slowly at first and steeply near the end (`skip_weight`);
  each × `0.5 ^ (days / 30)`. A download of the user's own weighs nothing: such a track is in the profile (`downloaded`,
  the stash, fallback seeds) with the score of its other events, 0 without them. ♥ that an import of another service
  set don't count (a like whose provenance is the import, `taste_math`).
- A track is known by its catalog `ref` and/or its Navidrome song; `key` is `nd:<song>` when the library has it
  (the key of its audio vector), else the `ref`.
- Seeds: up to `seeds` best tracks of the last 30 days, ≤ 2 of an artist; without such — own ♥ and downloads, the
  newest first; a new user without any — the top tracks of the artists picked on «Что вы слушаете?».
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from itertools import zip_longest
from typing import Any

from app.catalog.models import CatalogTrack
from app.matching.normalize import fingerprint, normalize_artist, normalize_title
from app.mixes.embedder import song_key

log = logging.getLogger(__name__)

HALF_LIFE_DAYS = 30
W_LIKE, W_FINISH, W_SKIP, W_DISLIKE = 1.0, 2.0, -1.0, -5.0
W_SKIP_MAX = 2.0  # a skip after 30 s, at the very end
EARLY_SKIP_S = 30
SKIP_CURVE = 3.0  # the bend of `skip_weight`: half of the rest heard gives W_SKIP_MAX / (2 + SKIP_CURVE)
HISTORY_DAYS = 365
SEED_DAYS = 30


def decay(at: datetime | None, now: datetime) -> float:
    if at is None:
        return 1.0
    return 0.5 ** (max(0.0, (now - at).total_seconds()) / 86400 / HALF_LIFE_DAYS)


def heard_seconds(position_s: float | None, listened_ms: int | None = None) -> float | None:
    """Actual seconds heard for skip/heard decisions: prefers measured `listened_ms`, falling back to scrubber
    `position_s` for legacy events (or Navidrome scrobbles) that predate `listened_ms`."""
    if listened_ms is not None:
        return max(0.0, listened_ms / 1000.0)
    return position_s


def skip_weight(position_s: float, duration_s: float | None) -> float:
    """A skip after the first 30 s: x — the share heard of the track past them, the weight a hyperbola from 0 at
    x = 0 to `W_SKIP_MAX` at x = 1 (x / (1 + c·(1 − x))), so a skip near the end counts almost as a listen."""
    if not duration_s or duration_s <= EARLY_SKIP_S:
        return 0.0
    x = min(max((position_s - EARLY_SKIP_S) / (duration_s - EARLY_SKIP_S), 0.0), 1.0)
    return W_SKIP_MAX * x / (1 + SKIP_CURVE * (1 - x))


def artist_key(name: str | None) -> str:
    n = normalize_artist(name or "")
    return n.latin or n.text


def artist_keys_of(artist: str | None, artists: Sequence[str] | None = None,
                   title: str | None = None) -> tuple[str, ...]:
    """Normalized keys of every artist credited on a track (main, additional artists, and feat. guests)."""
    seen: dict[str, None] = {}
    for raw in [*(artists or ()), artist or ""]:
        if not raw:
            continue
        n = normalize_artist(raw)
        if k := (n.latin or n.text):
            seen.setdefault(k, None)
        for guest in n.featured:
            if gk := artist_key(guest):
                seen.setdefault(gk, None)
    if title:
        for guest in normalize_title(title).featured:
            if gk := artist_key(guest):
                seen.setdefault(gk, None)
    return tuple(seen)


@dataclass
class TasteTrack:
    key: str
    ref: str | None = None
    nd_song_id: str | None = None
    artist: str = ""
    title: str = ""
    duration_s: int | None = None
    score: float = 0.0
    last_played: datetime | None = None
    last_event: datetime | None = None  # any event of the user with it (the seeds' 30 days)
    liked: bool = False  # own ♥ now
    downloaded: bool = False  # the user downloaded it themselves
    track: CatalogTrack | None = None  # the catalog record (artist ref for Deezer radio)
    positive_raw: float = 0.0
    negative: float = 0.0
    last_positive: datetime | None = None
    last_heard: datetime | None = None
    heard30: bool = False
    album_liked: bool = False
    positive_age: float | None = None

    @property
    def familiar(self) -> bool:
        return self.heard30 or self.liked or self.downloaded or self.album_liked

    @property
    def fp(self) -> str:
        return fingerprint(self.artist, self.title) if self.artist and self.title else ""


@dataclass
class Profile:
    user_id: int
    now: datetime
    tracks: dict[str, TasteTrack] = field(default_factory=dict)
    artists: dict[str, float] = field(default_factory=dict)  # artist key -> sum of its tracks' scores
    artist_names: dict[str, str] = field(default_factory=dict)
    artist_listens: dict[str, int] = field(default_factory=dict)  # listens (finish, skip ≥ 30 s) per artist
    by_id: dict[str, str] = field(default_factory=dict)  # ref / nd:<song> / fingerprint -> track key
    disliked_ids: set[str] = field(default_factory=set)  # refs and nd:<song> of disliked tracks
    disliked_artist_refs: set[str] = field(default_factory=set)
    disliked_artists: set[str] = field(default_factory=set)  # artist keys
    picked_artists: list[dict[str, Any]] = field(default_factory=list)  # onboarding: [{ref, name}]

    def find(self, *, ref: str | None = None, nd_song_id: str | None = None, fp: str | None = None) -> TasteTrack | None:
        for k in (ref, song_key(nd_song_id) if nd_song_id else None, fp):
            if k and (key := self.by_id.get(k)):
                return self.tracks[key]
        return None

    def known(self, *, ref: str | None = None, nd_song_id: str | None = None, fp: str | None = None) -> bool:
        """In the user's history: heard, liked, downloaded or disliked."""
        return self.find(ref=ref, nd_song_id=nd_song_id, fp=fp) is not None

    def disliked(self, *, ref: str | None, nd_song_id: str | None, artist: str, artist_ref: str | None,
                 artists: Any = (), artist_refs: Any = ()) -> bool:
        """The track is marked «Не нравится», or one of its artists is — the main one or any credited with them
        (`artists`, `artist_refs`): a track a hidden artist only features on is theirs too."""
        if (ref and ref in self.disliked_ids) or (nd_song_id and song_key(nd_song_id) in self.disliked_ids):
            return True
        # an artist is told by the catalog's record of them; by the name only where the track gives no record —
        # a namesake of somebody hidden is not hidden
        credited = [(artist, artist_ref), *zip_longest(artists or (), artist_refs or ())]
        return any((r in self.disliked_artist_refs) if r else bool(a and artist_key(a) in self.disliked_artists)
                   for a, r in credited)

    @property
    def empty(self) -> bool:
        return not any(t.score > 0 or t.liked or t.downloaded for t in self.tracks.values()) and not self.picked_artists

    def top_artists(self, n: int) -> list[str]:
        return [a for a, sc in sorted(self.artists.items(), key=lambda x: -x[1]) if sc > 0][:n]

    def vector_profile(self) -> dict[str, float]:
        """Track key -> score for the embedder's weighted centers (positive and negative)."""
        return {k: round(t.score, 4) for k, t in self.tracks.items() if abs(t.score) > 1e-3}

    def seeds(self, n: int, max_per_artist: int = 2) -> list[TasteTrack]:
        since = self.now - timedelta(days=SEED_DAYS)
        recent = sorted((t for t in self.tracks.values() if t.score > 0 and t.last_event and t.last_event >= since),
                        key=lambda t: -t.score)
        pool = recent or sorted((t for t in self.tracks.values() if (t.liked or t.downloaded) and t.score >= 0),
                                key=lambda t: t.last_event or datetime.min, reverse=True)
        out: list[TasteTrack] = []
        per: dict[str, int] = {}
        for t in pool:
            a = artist_key(t.artist)
            if not t.artist or not t.title or per.get(a, 0) >= max_per_artist:
                continue
            per[a] = per.get(a, 0) + 1
            out.append(t)
            if len(out) >= n:
                break
        return out


