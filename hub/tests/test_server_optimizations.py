"""Tests for Phase 2 server performance optimizations and background schedule policy."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from app import background_policy
from app.jobs import scan_schedule
from app.library import cards, probe
from app.net import Priority, _priority


def test_background_policy_windows() -> None:
    pol_24 = background_policy.BackgroundPolicy(mode="gentle_24_7", start_hour=1, end_hour=8)
    assert background_policy.is_active_now(pol_24, datetime(2026, 12, 15, 12, 0, tzinfo=UTC))

    # Window 01:00..08:00 in local timezone (default Europe/Moscow = UTC+3 or UTC in test env)
    pol_night = background_policy.BackgroundPolicy(mode="scheduled", start_hour=1, end_hour=8)
    tz = background_policy._tz()
    assert background_policy.is_active_now(pol_night, datetime(2026, 12, 15, 1, 0, tzinfo=tz))
    assert background_policy.is_active_now(pol_night, datetime(2026, 12, 15, 7, 59, tzinfo=tz))
    assert not background_policy.is_active_now(pol_night, datetime(2026, 12, 15, 8, 0, tzinfo=tz))
    assert not background_policy.is_active_now(pol_night, datetime(2026, 12, 15, 14, 30, tzinfo=tz))

    wait_s = background_policy.seconds_until_window(pol_night, datetime(2026, 12, 15, 23, 0, tzinfo=tz))
    assert 7190 <= wait_s <= 7210

    # Midnight wrap-around window: 23:00..06:00
    pol_wrap = background_policy.BackgroundPolicy(mode="scheduled", start_hour=23, end_hour=6)
    assert background_policy.is_active_now(pol_wrap, datetime(2026, 12, 15, 23, 30, tzinfo=tz))
    assert background_policy.is_active_now(pol_wrap, datetime(2026, 12, 15, 5, 59, tzinfo=tz))
    assert not background_policy.is_active_now(pol_wrap, datetime(2026, 12, 15, 6, 0, tzinfo=tz))
    assert not background_policy.is_active_now(pol_wrap, datetime(2026, 12, 15, 22, 59, tzinfo=tz))


def test_probe_yielding_caps_ffmpeg_threads_in_background() -> None:
    fg = probe.yielding("ffmpeg", "-i", "a.mp3", "-f", "null", "-")
    assert "-threads" not in fg

    tok = _priority.set(Priority(background=True))
    try:
        bg = probe.yielding("ffmpeg", "-i", "a.mp3", "-f", "null", "-")
        assert "-threads" in bg
        idx = bg.index("-threads")
        assert bg[idx + 1] == "1"
        assert "-filter_threads" in bg
    finally:
        _priority.reset(tok)


def test_cards_compute_stale_ids_pure_helper() -> None:
    song_a = {"id": "s1", "title": "Track A", "artist": "Art"}
    dig_a = cards._digest(song_a)
    rows = [
        (1, dig_a, "s1"),
        (2, "outdated-digest", "s1"),
        (3, None, None),
        (4, "old", None),
    ]
    stale = cards._compute_stale_ids(rows, {"s1": song_a})
    assert set(stale) == {2, 4}


def test_background_scan_delay_coalescing() -> None:
    assert scan_schedule.BACKGROUND_SCAN_DELAY_S >= 180


@pytest.mark.asyncio
async def test_background_policy_db_roundtrip(hub_env) -> None:
    from app import db

    background_policy.reset_cache()
    async with db.session_scope() as s:
        initial = await background_policy.read(s)
        assert initial.mode == "gentle_24_7"

        saved = await background_policy.save(s, mode="scheduled", start_hour=2, end_hour=7)
        assert saved == background_policy.BackgroundPolicy(mode="scheduled", start_hour=2, end_hour=7)

    background_policy.reset_cache()
    async with db.session_scope() as s:
        reloaded = await background_policy.read(s)
        assert reloaded == saved


def test_tray_summary_local_request_guard() -> None:
    from types import SimpleNamespace
    from app.api.system import _is_direct_local_request

    def req(host: str, client: str, headers: dict[str, str] | None = None):
        hdrs = {"host": host, **(headers or {})}
        return SimpleNamespace(headers=hdrs, client=SimpleNamespace(host=client))

    assert _is_direct_local_request(req("127.0.0.1:4381", "127.0.0.1"))
    assert _is_direct_local_request(req("localhost:4381", "172.18.0.1"))
    assert not _is_direct_local_request(req("127.0.0.1:4381", "127.0.0.1", {"x-forwarded-for": "1.2.3.4"}))
    assert not _is_direct_local_request(req("music.example.com", "172.18.0.1"))
    assert not _is_direct_local_request(req("127.0.0.1:4381", "8.8.8.8"))
