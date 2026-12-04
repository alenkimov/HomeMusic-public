"""How long the Hub takes to answer what the app asks it, by what is asked (`/api/artists/:id`, not each artist):
how many times, the median, the slowest in twenty, the slowest, how much it weighs. Kept in the api process's memory
since it started (or since asked to start over), read with `scripts/diag.py timings` — what to make faster first is
what costs the most time all told.

The event stream and audio are not counted: they last as long as they are listened to."""

from __future__ import annotations

import re
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Any

from app.models import utcnow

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


kinds: dict[str, _Kind] = {}
since = utcnow()


def kind_of(method: str, path: str) -> str:
    return method + " " + "/".join(":id" if _ONE.match(part) else part for part in path.split("/"))


def note(kind: str, took_s: float, size: int) -> None:
    k = kinds.setdefault(kind, _Kind())
    k.count += 1
    k.total_s += took_s
    k.max_s = max(k.max_s, took_s)
    k.bytes += size
    k.latest.append(took_s)


def report(limit: int = 40) -> dict[str, Any]:
    def at(values: list[float], share: float) -> float:
        return values[min(len(values) - 1, int(len(values) * share))] if values else 0.0

    rows = []
    for kind, k in kinds.items():
        latest = sorted(k.latest)
        rows.append({"what": kind, "count": k.count, "total_s": round(k.total_s, 1),
                     "median_ms": round(at(latest, 0.5) * 1000), "p95_ms": round(at(latest, 0.95) * 1000),
                     "max_ms": round(k.max_s * 1000), "avg_kb": round(k.bytes / k.count / 1024, 1)})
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

        async def counted(message):
            nonlocal size
            if message["type"] == "http.response.body":
                size += len(message.get("body", b""))
                if not message.get("more_body"):
                    note(kind_of(scope["method"], path), time.monotonic() - t0, size)
            await send(message)

        await self.app(scope, receive, counted)
