"""Asking the catalogs for a request: how each source is doing while it answers (the page shows it), and the
ref of a record the request names."""

from __future__ import annotations

import time
from collections.abc import Awaitable, Callable
from typing import Literal

from fastapi import HTTPException

from app.catalog.models import (
    CATALOG_SERVICES,
    split_ref,
)

EmitProgress = Callable[[str, object], None]


SourceState = Literal["searching", "ready", "empty", "error"]


class SourceProgress:
    """Combine concurrent work and a pending background job into one status per service."""

    def __init__(self, emit: EmitProgress):
        self.emit = emit
        self.active: dict[str, int] = {}
        self.states: dict[str, SourceState] = {}
        self.outcomes: dict[str, SourceState] = {}
        self.pending: set[str] = set()

    def _state(self, service: str, state: SourceState) -> None:
        if self.states.get(service) != state:
            self.states[service] = state
            self.emit("source", {"service": service, "state": state})

    async def follow[T](self, service: str, work: Awaitable[T], outcome: Callable[[T], SourceState]) -> T:
        self.active[service] = self.active.get(service, 0) + 1
        self._state(service, "searching")
        result_state: SourceState = "error"
        try:
            result = await work
            result_state = outcome(result)
            return result
        except HTTPException as exc:
            if exc.status_code == 404:
                result_state = "empty"
            raise
        finally:
            if result_state == "searching":
                self.pending.add(service)
            else:
                priority = {"empty": 0, "ready": 1, "error": 2}
                previous = self.outcomes.get(service, "empty")
                if priority[result_state] > priority[previous]:
                    self.outcomes[service] = result_state
            self.active[service] -= 1
            if not self.active[service] and service not in self.pending:
                self._state(service, self.outcomes.get(service, "empty"))


def availability(result: object) -> SourceState:
    return "ready" if result else "empty"


async def tracked[T](progress: SourceProgress | None, source: str, work: Awaitable[T],
                      outcome: Callable[[T], SourceState] = availability) -> T:
    if progress is None:
        return await work
    return await progress.follow(CATALOG_SERVICES.get(source, source), work, outcome)


def ref_parts(ref: str) -> tuple[str, str]:
    try:
        return split_ref(ref)
    except ValueError as e:
        raise HTTPException(400, "Неверная ссылка на каталог") from e


class SourceTimer(SourceProgress):
    """The progress the page reports (if it does), and how long each catalog took, for the log; `errors`: the
    catalogs that failed (the warming waits longer then)."""

    def __init__(self, inner: SourceProgress | None = None):
        super().__init__(inner.emit if inner is not None else (lambda kind, data: None))
        self.inner = inner
        self.took: dict[str, float] = {}
        self.errors: set[str] = set()

    async def follow[T](self, service: str, work: Awaitable[T], outcome: Callable[[T], SourceState]) -> T:
        t0 = time.monotonic()
        try:
            if self.inner is not None:
                return await self.inner.follow(service, work, outcome)
            return await super().follow(service, work, outcome)
        except HTTPException as e:
            if e.status_code != 404:
                self.errors.add(service)
            raise
        except Exception:
            self.errors.add(service)
            raise
        finally:
            self.took[service] = max(self.took.get(service, 0.0), time.monotonic() - t0)

    def said(self) -> str:
        took = ", ".join(f"{k} {v:.1f} s" for k, v in sorted(self.took.items(), key=lambda kv: -kv[1]))
        return f"slowest: {took or 'nothing asked'}" + (f"; failed: {', '.join(sorted(self.errors))}" if self.errors else "")
