"""Two tracklists side by side: which of their tracks are one recording.

The tracks are laid in their order (disc, number) and paired the way two versions of a text are compared: in order,
a track of either side may have nothing across from it (a bonus track, a track not downloaded). Two tracks may be
paired when nothing tells them apart and something tells them alike: their recording codes are one, or both are as
long, within `TOLERANCE` (the catalogs round a length differently, by a second); and they are of one version
(«Live» is not the studio recording) and say the same of their explicitness. Names are not compared: a catalog
writes them in its own language («Android Girl» / «アンドロイドガール»).

Of all the pairings the one with the most pairs is taken (the longest common subsequence, by the rule above) —
`align`. A tracklist of a release is the whole of it when every track of each side found its pair (`whole`).
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass

from app.identity.recordings import TRACKLIST_S, Recording, compare
from app.matching.normalize import clean_isrc

TOLERANCE = TRACKLIST_S


@dataclass(frozen=True)
class Item:
    """A track as tracklists are compared: its length (s), recording code, version and explicitness."""

    length: int | None = None
    code: str | None = None
    version: str = ""
    explicit: bool | None = None


def alike(a: Item, b: Item) -> bool:
    """One recording, as far as two tracks say."""
    left, right = (Recording(duration=item.length, codes=frozenset((item.code,)) if item.code else frozenset(),
                             version=item.version or None, explicit=item.explicit) for item in (a, b))
    evidence = compare(left, right, tolerance=TOLERANCE)
    return not evidence.conflicts and (evidence.same_code or evidence.duration_delta is not None)


@dataclass(frozen=True)
class Alignment:
    pairs: tuple[tuple[int, int], ...]  # (left index, right index), in order
    left: int  # how many tracks each side has
    right: int
    codes: int  # pairs whose recording codes agree

    @property
    def whole(self) -> bool:
        """Every track of each side has its pair: one tracklist."""
        return len(self.pairs) == self.left == self.right and self.left > 0

    @property
    def all_coded(self) -> bool:
        """Every pair agrees by its recording code, not by its length alone."""
        return self.whole and self.codes == len(self.pairs)


def pair_positions_matrix(weights: list[list[int]]) -> tuple[tuple[int, int], ...]:
    """Pair in order given a precomputed `n x m` weight matrix, maximizing matches and then their strength."""
    n = len(weights)
    m = len(weights[0]) if n else 0
    if not n or not m:
        return ()
    best = [[0] * (m + 1) for _ in range(n + 1)]
    pair_value = 1 + min(n, m) * max((max(row, default=0) for row in weights), default=0)
    for i in range(n - 1, -1, -1):
        row = weights[i]
        best_i = best[i]
        best_next = best[i + 1]
        for j in range(m - 1, -1, -1):
            strength = row[j]
            v = best_next[j]
            if best_i[j + 1] > v:
                v = best_i[j + 1]
            if strength:
                cand = best_next[j + 1] + pair_value + strength
                if cand > v:
                    v = cand
            best_i[j] = v
    pairs: list[tuple[int, int]] = []
    i = j = 0
    while i < n and j < m:
        strength = weights[i][j]
        if strength and best[i][j] == best[i + 1][j + 1] + pair_value + strength:
            pairs.append((i, j))
            i, j = i + 1, j + 1
        elif best[i + 1][j] >= best[i][j + 1]:
            i += 1
        else:
            j += 1
    return tuple(pairs)


def pair_positions[T](left: Sequence[T], right: Sequence[T], weight: Callable[[T, T], int]) -> tuple[tuple[int, int], ...]:
    """Pair in order, maximizing the number of matches and then their strength."""
    weights = [[weight(a, b) for b in right] for a in left]
    return pair_positions_matrix(weights)


def align(left: Sequence[Item], right: Sequence[Item]) -> Alignment:
    pairs = pair_positions(left, right, alike)
    codes = sum(1 for i, j in pairs if (code := clean_isrc(left[i].code)) and code == clean_isrc(right[j].code))
    return Alignment(pairs, len(left), len(right), codes)
