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

from collections.abc import Sequence
from dataclasses import dataclass

TOLERANCE = 2  # seconds


@dataclass(frozen=True)
class Item:
    """A track as tracklists are compared: its length (s), recording code, version and explicitness."""

    length: int | None = None
    code: str | None = None
    version: str = ""
    explicit: bool | None = None


def alike(a: Item, b: Item) -> bool:
    """One recording, as far as two tracks say."""
    codes = bool(a.code and b.code)
    if codes and a.code.upper() != b.code.upper():
        return False
    if a.version != b.version:
        return False
    if a.explicit is not None and b.explicit is not None and a.explicit != b.explicit:
        return False
    if a.length and b.length:
        return abs(a.length - b.length) <= TOLERANCE
    return codes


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


def align(left: Sequence[Item], right: Sequence[Item]) -> Alignment:
    """The pairing of the two lists with the most pairs (in order, gaps allowed)."""
    n, m = len(left), len(right)
    best = [[0] * (m + 1) for _ in range(n + 1)]
    for i in range(n - 1, -1, -1):
        for j in range(m - 1, -1, -1):
            best[i][j] = max(best[i + 1][j], best[i][j + 1],
                             best[i + 1][j + 1] + 1 if alike(left[i], right[j]) else 0)
    pairs: list[tuple[int, int]] = []
    i = j = 0
    while i < n and j < m:
        if alike(left[i], right[j]) and best[i][j] == best[i + 1][j + 1] + 1:
            pairs.append((i, j))
            i, j = i + 1, j + 1
        elif best[i + 1][j] >= best[i][j + 1]:
            i += 1
        else:
            j += 1
    codes = sum(1 for i, j in pairs if left[i].code and right[j].code)
    return Alignment(tuple(pairs), n, m, codes)
