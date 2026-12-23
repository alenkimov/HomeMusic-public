"""A candidate song of a mix: the catalog's track, the generators that gave it and where, what is known of it, and
its score."""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any

from app.catalog.models import CatalogTrack
from app.config import get_settings
from app.mixes import embedder
from app.mixes.taste import artist_key, artist_keys_of


@dataclass
class Cand:
    track: CatalogTrack
    gens: dict[str, int] = field(default_factory=dict)  # generator -> best position in its list
    familiar: bool = False
    nd_song_id: str | None = None
    library_track_id: int | None = None
    sim: float | None = None
    score: float = 0.0
    # analytics of a mix's song, set by `build`: the parts of its score, what the profile knew of it
    parts: dict[str, Any] | None = None
    known: dict[str, Any] | None = None

    @property
    def key(self) -> str:
        """The audio vector key: the library song, else the catalog track."""
        return embedder.song_key(self.nd_song_id) if self.nd_song_id else self.track.ref

    @property
    def artist(self) -> str:
        return artist_key(self.track.artist)

    @property
    def artist_keys(self) -> tuple[str, ...]:
        return artist_keys_of(self.track.artist, self.track.artists, self.track.title)

    @property
    def generator(self) -> str:
        w = get_settings().cfg.mixes.weights
        return max(self.gens, key=lambda g: w.get(g, 0.5) / math.log2(self.gens[g] + 2))

    def features(self) -> dict[str, Any]:
        return {"track": self.track.model_dump(mode="json"), "generators": self.gens, "sim": self.sim,
                "rank": self.track.rank, "familiar": self.familiar, "score_parts": self.parts, "profile": self.known}
