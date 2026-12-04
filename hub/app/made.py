"""What is costly to make and asked for often, kept made: the latest made for each key (a user), with the version
of what it was made of — a short word the database says in one pass (`tags.version`, `stats._version`…). Asked
with the same version, it is given as it is; with another, made anew. `keep_s`: kept that long at most, for what is
made of more than its version tells (names, pictures shown beside it)."""

from __future__ import annotations

import time
from collections.abc import Awaitable, Callable, Hashable


class Made[T]:
    def __init__(self, keep_s: float | None = None):
        self.keep_s = keep_s
        self._made: dict[Hashable, tuple[str, float, T]] = {}

    async def get(self, key: Hashable, version: str, make: Callable[[], Awaitable[T]]) -> T:
        hit = self._made.get(key)
        if hit is not None and hit[0] == version and (self.keep_s is None or time.monotonic() - hit[1] < self.keep_s):
            return hit[2]
        value = await make()
        self._made[key] = (version, time.monotonic(), value)
        return value

    def clear(self) -> None:
        self._made.clear()
