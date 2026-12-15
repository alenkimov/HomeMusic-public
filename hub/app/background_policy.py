"""Server-wide policy for heavy background loops: gentle 24/7 pacing vs user-defined schedule window.

Stored in `app_settings` under `KEY = "background_policy"` and mirrored between the API and worker
processes via `app.relay`. Manual user actions (on-demand lyrics translation, opening an artist page,
manual downloads/uploads) are never blocked by this policy.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app import relay
from app.config import get_settings
from app.db import session_scope
from app.models.system import AppSetting

log = logging.getLogger(__name__)

KEY = "background_policy"
RELAY_EVENT = "bg_policy"
CACHE_TTL_S = 30.0

PolicyMode = Literal["gentle_24_7", "scheduled"]


@dataclass(frozen=True)
class BackgroundPolicy:
    mode: PolicyMode = "gentle_24_7"
    start_hour: int = 1
    end_hour: int = 8


_cached: BackgroundPolicy | None = None
_cached_at = 0.0
_change_event: asyncio.Event | None = None
_wake_callbacks: list[Callable[[], None]] = []


def _tz() -> ZoneInfo:
    name = (get_settings().timezone or "UTC").strip() or "UTC"
    try:
        return ZoneInfo(name)
    except ZoneInfoNotFoundError:
        return ZoneInfo("UTC")


def timezone_name() -> str:
    return str(_tz())


def normalize(raw: object) -> BackgroundPolicy:
    if not isinstance(raw, dict):
        return BackgroundPolicy()
    mode_raw = raw.get("mode")
    mode: PolicyMode = "scheduled" if mode_raw == "scheduled" else "gentle_24_7"
    try:
        start = int(raw.get("start_hour", 1)) % 24
    except (TypeError, ValueError):
        start = 1
    try:
        end = int(raw.get("end_hour", 8)) % 24
    except (TypeError, ValueError):
        end = 8
    return BackgroundPolicy(mode=mode, start_hour=start, end_hour=end)


def to_dict(policy: BackgroundPolicy) -> dict[str, object]:
    return {"mode": policy.mode, "start_hour": policy.start_hour, "end_hour": policy.end_hour}


def _local_now(now: datetime | None = None) -> datetime:
    tz = _tz()
    if now is None:
        return datetime.now(tz)
    if now.tzinfo is None:
        return now.replace(tzinfo=UTC).astimezone(tz)
    return now.astimezone(tz)


def is_active_now(policy: BackgroundPolicy, now: datetime | None = None) -> bool:
    """True when heavy background loops are permitted to run right now."""
    if policy.mode != "scheduled":
        return True
    if policy.start_hour == policy.end_hour:
        return True
    hour = _local_now(now).hour
    if policy.start_hour < policy.end_hour:
        return policy.start_hour <= hour < policy.end_hour
    return hour >= policy.start_hour or hour < policy.end_hour


def seconds_until_window(policy: BackgroundPolicy, now: datetime | None = None) -> float:
    """Seconds until the next scheduled window starts (0.0 when active now)."""
    if is_active_now(policy, now):
        return 0.0
    cur = _local_now(now)
    target = cur.replace(hour=policy.start_hour, minute=0, second=0, microsecond=0)
    if target <= cur:
        target += timedelta(days=1)
    return max(1.0, (target - cur).total_seconds())


def window_label(policy: BackgroundPolicy) -> str:
    return f"{policy.start_hour:02d}:00–{policy.end_hour:02d}:00"


def pause_note(policy: BackgroundPolicy) -> str:
    return f"Тихий режим до {policy.start_hour:02d}:00 (окно {window_label(policy)})"


async def read(s: AsyncSession) -> BackgroundPolicy:
    global _cached, _cached_at
    row = await s.get(AppSetting, KEY)
    policy = normalize(row.value_json if row is not None else None)
    _cached = policy
    _cached_at = time.monotonic()
    return policy


async def save(s: AsyncSession, *, mode: PolicyMode, start_hour: int, end_hour: int) -> BackgroundPolicy:
    global _cached, _cached_at
    policy = normalize({"mode": mode, "start_hour": start_hour, "end_hour": end_hour})
    payload = to_dict(policy)
    row = await s.get(AppSetting, KEY)
    if row is None:
        s.add(AppSetting(key=KEY, value_json=payload))
    else:
        row.value_json = payload
    await s.flush()
    _cached = policy
    _cached_at = time.monotonic()
    _notify_local()
    relay.send(RELAY_EVENT, **payload)
    return policy


async def current() -> BackgroundPolicy:
    """Cached policy read (refreshes from DB at most once every `CACHE_TTL_S` or on relay event)."""
    global _cached, _cached_at
    now = time.monotonic()
    if _cached is not None and now - _cached_at < CACHE_TTL_S:
        return _cached
    try:
        async with session_scope() as s:
            return await read(s)
    except (SQLAlchemyError, OSError):
        return _cached or BackgroundPolicy()


def register_wake(cb: Callable[[], None]) -> None:
    if cb not in _wake_callbacks:
        _wake_callbacks.append(cb)


def _notify_local() -> None:
    if _change_event is not None:
        _change_event.set()
    for cb in list(_wake_callbacks):
        with contextlib.suppress(Exception):
            cb()


@relay.on(RELAY_EVENT)
def _on_relay(msg: dict[str, object]) -> None:
    global _cached, _cached_at
    _cached = normalize(msg)
    _cached_at = time.monotonic()
    _notify_local()


async def sleep_until_allowed(*, max_sleep_s: float = 300.0) -> BackgroundPolicy | None:
    """Wait while outside the scheduled window; returns the active policy once allowed (or None if still waiting)."""
    global _change_event
    policy = await current()
    if is_active_now(policy):
        return policy
    wait_s = min(max_sleep_s, seconds_until_window(policy))
    if _change_event is None:
        _change_event = asyncio.Event()
    _change_event.clear()
    with contextlib.suppress(TimeoutError):
        await asyncio.wait_for(_change_event.wait(), timeout=wait_s)
    policy = await current()
    return policy if is_active_now(policy) else None


def reset_cache() -> None:
    """Test helper."""
    global _cached, _cached_at
    _cached = None
    _cached_at = 0.0
