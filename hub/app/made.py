"""What is costly to make and asked for often, kept made: the latest made for each key (a user), with the version
of what it was made of — a short word the database says in one pass (`tags.version`, `stats._version`…). Asked
with the same version, it is given as it is; with another, made anew — once, however many ask for it at the same time (all clients ask together when the Hub tells them
something changed). `keep_s`: kept that long at most, for what is made of more than its version tells (names,
pictures shown beside it)."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable, Hashable


class Made[T]:
    def __init__(self, keep_s: float | None = None):
        self.keep_s = keep_s
        self._made: dict[Hashable, tuple[str, float, T]] = {}
        self._making: dict[tuple[Hashable, str], asyncio.Future[T]] = {}

    async def get(self, key: Hashable, version: str, make: Callable[[], Awaitable[T]]) -> T:
        hit = self._made.get(key)
        if hit is not None and hit[0] == version and (self.keep_s is None or time.monotonic() - hit[1] < self.keep_s):
            return hit[2]
        hit = None  # release frame reference to the old value before awaiting make()
        if (making := self._making.get((key, version))) is not None:
            return await asyncio.shield(making)
        # Drop the stale entry before awaiting make() so large cached payloads do not peak at 2x RAM.
        self._made.pop(key, None)
        done: asyncio.Future[T] = asyncio.get_running_loop().create_future()
        self._making[(key, version)] = done
        try:
            value = await make()
        except asyncio.CancelledError:
            done.cancel()
            raise
        except BaseException as e:
            done.set_exception(e)
            done.exception()  # told to whoever waits; not left «never retrieved» when no one does
            raise
        finally:
            self._making.pop((key, version), None)
        done.set_result(value)
        self._made[key] = (version, time.monotonic(), value)
        return value

    def clear(self) -> None:
        self._made.clear()
        self._making.clear()
