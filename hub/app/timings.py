"""How long the Hub takes to answer what the app asks it, by what is asked (`/api/artists/:id`, not each artist):
how many times, the median, the slowest in twenty, the slowest, how much it weighs — and of the time, how much went
to the database and to Navidrome (`spend`), with the slowest statement it made the database run. Kept in the api process's memory
since it started (or since asked to start over), read with `scripts/diag.py timings` — what to make faster first is
what costs the most time all told.

The event stream and audio are not counted: they last as long as they are listened to."""

from __future__ import annotations

import re
import time
from collections import deque
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.base import utcnow

KEEP = 300  # the latest answers of a kind whose times the median and the slowest in twenty are told by
_SKIP = ("/api/events", "/api/listen", "/api/diag/")
# a part of the address that names one of many (an id, a catalog's ref): counted as one kind
_ONE = re.compile(r"^(?:\d+|[a-z]{2}(?::|%3A).+|[0-9a-f-]{16,}|lib(?::|%3A).+)$", re.I)


@dataclass
class _Kind:
    count: int = 0
    total_s: float = 0.0
    max_s: float = 0.0
    bytes: int = 0
    latest: deque = field(default_factory=lambda: deque(maxlen=KEEP))
    db_s: float = 0.0
    nd_s: float = 0.0
    worst_sql: tuple[float, str] = (0.0, "")
    phases: dict[str, float] = field(default_factory=dict)


@dataclass
class _Spent:
    """What one answer spent its time on, while it is made."""
    db_s: float = 0.0
    nd_s: float = 0.0
    worst_sql: tuple[float, str] = (0.0, "")
    phases: dict[str, float] = field(default_factory=dict)


_spent: ContextVar[_Spent | None] = ContextVar("timings_spent", default=None)


@contextmanager
def phase(name: str):
    """A step of making an answer, timed as its own (`report`: the steps of each kind of answer, all told)."""
    spent = _spent.get()
    started = time.monotonic()
    try:
        yield
    finally:
        if spent is not None:
            spent.phases[name] = spent.phases.get(name, 0.0) + time.monotonic() - started


def detach() -> None:
    """A task started by an answer and going on after it (its context a copy of the answer's): its time is its own."""
    _spent.set(None)


def spend(where: str, seconds: float, statement: str | None = None) -> None:
    """Time an answer being made spent waiting for the database ("db") or Navidrome ("nd")."""
    spent = _spent.get()
    if spent is None:
        return
    if where == "db":
        spent.db_s += seconds
        if statement is not None and seconds > spent.worst_sql[0]:
            spent.worst_sql = (seconds, " ".join(statement.split())[:300])
    else:
        spent.nd_s += seconds


kinds: dict[str, _Kind] = {}
since = utcnow()


def kind_of(method: str, path: str) -> str:
    return method + " " + "/".join(":id" if _ONE.match(part) else part for part in path.split("/"))


def note(kind: str, took_s: float, size: int, spent: _Spent | None = None) -> None:
    k = kinds.setdefault(kind, _Kind())
    k.count += 1
    k.total_s += took_s
    k.max_s = max(k.max_s, took_s)
    k.bytes += size
    k.latest.append(took_s)
    if spent is not None:
        k.db_s += spent.db_s
        k.nd_s += spent.nd_s
        if spent.worst_sql[0] > k.worst_sql[0]:
            k.worst_sql = spent.worst_sql
        for name, seconds in spent.phases.items():
            k.phases[name] = k.phases.get(name, 0.0) + seconds


def report(limit: int = 40) -> dict[str, Any]:
    def at(values: list[float], share: float) -> float:
        return values[min(len(values) - 1, int(len(values) * share))] if values else 0.0

    rows = []
    for kind, k in kinds.items():
        latest = sorted(k.latest)
        rows.append({"what": kind, "count": k.count, "total_s": round(k.total_s, 1),
                     "median_ms": round(at(latest, 0.5) * 1000), "p95_ms": round(at(latest, 0.95) * 1000),
                     "max_ms": round(k.max_s * 1000), "avg_kb": round(k.bytes / k.count / 1024, 1),
                     "db_s": round(k.db_s, 2), "nd_s": round(k.nd_s, 2),
                     "worst_sql_ms": round(k.worst_sql[0] * 1000), "worst_sql": k.worst_sql[1],
                     "phases": {n: round(sec, 2) for n, sec in sorted(k.phases.items(), key=lambda x: -x[1])}})
    rows.sort(key=lambda r: -r["total_s"])
    return {"since": since.isoformat(), "rows": rows[:limit]}


def reset() -> None:
    global since
    kinds.clear()
    since = utcnow()


class TimingMiddleware:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        path = scope.get("path", "")
        if scope["type"] != "http" or not path.startswith("/api/") or path.startswith(_SKIP):
            return await self.app(scope, receive, send)
        t0 = time.monotonic()
        size = 0
        spent = _Spent()
        token = _spent.set(spent)

        async def counted(message):
            nonlocal size
            if message["type"] == "http.response.body":
                size += len(message.get("body", b""))
                if not message.get("more_body"):
                    note(kind_of(scope["method"], path), time.monotonic() - t0, size, spent)
            await send(message)

        try:
            await self.app(scope, receive, counted)
        finally:
            _spent.reset(token)



def timed_session():
    """The session class whose waits for the database count as the time of the answer they are made for (`spend`):
    what it is asked to run is waited for here, the statement told only when it is the slowest yet."""
    def timed(name: str):
        plain = getattr(AsyncSession, name)

        async def wrapper(self, *args, **kwargs):
            if _spent.get() is None:
                return await plain(self, *args, **kwargs)
            asked = time.monotonic()
            try:
                return await plain(self, *args, **kwargs)
            finally:
                took = time.monotonic() - asked
                spent = _spent.get()
                worst = took > spent.worst_sql[0] and args and not isinstance(args[0], type)
                spend("db", took, _said(args[0]) if worst else None)

        wrapper.__name__ = name
        return wrapper

    return type("TimedSession", (AsyncSession,), {n: timed(n) for n in (
        "execute", "scalar", "scalars", "get", "flush", "commit", "stream", "stream_scalars")})


def _said(statement) -> str:
    try:
        return str(statement)
    except (SQLAlchemyError, TypeError, ValueError):
        # Best-effort timing label: never fail a query just because SQL stringification broke.
        return type(statement).__name__
