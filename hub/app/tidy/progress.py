"""How far a look-through of the whole library has got: its step, how much of the step is done, what it did by
itself so far — for the page to show while it goes («Проверка · шаг 6 из 8 · Издания»).

The look-through is the worker's; the page is the api's. What the worker knows is written down (`AppSetting`
`tidy_progress`, read with the overview) and sent as it changes (`tidy_progress`, a few times a minute at the most);
gone when the look-through ends. A check of one track has no progress: it is over in a moment.
"""

from __future__ import annotations

import time
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.db import session_scope
from app.events import bus
from app.models.base import utcnow
from app.models.system import AppSetting
from app.tidy.areas import AREAS

KEY = "tidy_progress"
EVENT = "tidy_progress"
FLUSH_S = 2.0
# the steps of a look-through, in its order (`scan.run`, `recordings.run`)
STEPS: tuple[tuple[str, str], ...] = (
    ("titles", "Названия"),
    ("artists", "Исполнители и двойники"),
    ("cyrillic", "Кириллица в названиях"),
    ("doubles", "Одна запись дважды"),
    ("versions", "Версии песен"),
    ("lyrics", "Тексты песен"),
    ("editions", "Издания: поиск"),
    ("attach", "Издания: привязка"),
)
_INDEX = {key: i for i, (key, _) in enumerate(STEPS, 1)}


@dataclass
class _Run:
    run_id: int
    started_at: str = field(default_factory=lambda: utcnow().isoformat())
    step: str = ""
    step_started_at: str = ""
    done: int = 0
    total: int | None = None
    did: dict[str, int] = field(default_factory=dict)  # area of «Доверие» -> done by itself in this look-through
    flushed: float = 0.0

    def value(self) -> dict[str, Any]:
        return {"run_id": self.run_id, "started_at": self.started_at, "step": _INDEX.get(self.step, 0),
                "steps": len(STEPS), "key": self.step, "title": dict(STEPS).get(self.step, ""),
                "step_started_at": self.step_started_at, "done": self.done, "total": self.total,
                "did": [{"id": area, "title": _area_title(area), "count": n} for area, n in self.did.items()]}


def _area_title(area: str) -> str:
    return AREAS[area][0] if area in AREAS else area


# the look-through's own: another job of the worker going on beside it (a discography's check) is not counted
_current: ContextVar[_Run | None] = ContextVar("tidy_progress", default=None)


async def _flush(force: bool = False) -> None:
    run = _current.get()
    if run is None or (not force and time.monotonic() - run.flushed < FLUSH_S):
        return
    run.flushed = time.monotonic()
    value = run.value()
    async with session_scope() as s:
        row = await s.get(AppSetting, KEY)
        if row is None:
            s.add(AppSetting(key=KEY, value_json=value))
        else:
            row.value_json = value
    bus.broadcast(EVENT, value)


async def start(run_id: int) -> None:
    _current.set(_Run(run_id))


async def step(key: str, total: int | None = None) -> None:
    """The look-through is at this step now; `total`: how much there is to it, where it is known."""
    if (run := _current.get()) is None:
        return
    run.step, run.step_started_at, run.done, run.total = key, utcnow().isoformat(), 0, total
    await _flush(force=True)


async def more(n: int) -> None:
    """There is this much more to the step (what is found to be done by itself, kind after kind)."""
    if (run := _current.get()) is not None and n:
        run.total = (run.total or 0) + n
        await _flush()


async def tick(n: int = 1, *, area: str | None = None) -> None:
    """This much of the step is done; with `area`, done by itself in it."""
    if (run := _current.get()) is None:
        return
    run.done += n
    if area:
        run.did[area] = run.did.get(area, 0) + n
    await _flush()


async def finish() -> None:
    _current.set(None)
    async with session_scope() as s:
        if (row := await s.get(AppSetting, KEY)) is not None:
            await s.delete(row)
    bus.broadcast(EVENT, {})


async def now(s: AsyncSession) -> dict[str, Any] | None:
    """Where the look-through going on is, as last written down."""
    row = await s.get(AppSetting, KEY)
    return dict(row.value_json) if row is not None and row.value_json else None
