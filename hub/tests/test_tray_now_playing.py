"""Tests for tray monitor now_playing summary helper (used by Discord RPC)."""

from __future__ import annotations

from app import now_playing


def test_latest_live_for_tray_prefers_admin_and_ignores_paused():
    now_playing.clear_memory_state()
    assert now_playing.latest_live_for_tray({1}) is None

    now_playing.report_live(
        2,
        playing=True,
        artist="Artist Guest",
        title="Guest Track",
        position_s=10.0,
        duration_s=180.0,
    )
    now_playing.report_live(
        1,
        playing=True,
        artist="GONE.Fludd",
        title="КОД ГИАС",
        album="VOODOO CHILD",
        position_s=25.0,
        duration_s=200.0,
    )
    picked = now_playing.latest_live_for_tray({1})
    assert picked is not None
    assert picked["title"] == "КОД ГИАС"
    assert picked["artist"] == "GONE.Fludd"
    assert picked["album"] == "VOODOO CHILD"
    assert picked["started_at_ms"] is not None
    assert picked["ends_at_ms"] is not None
    assert int(picked["ends_at_ms"]) - int(picked["started_at_ms"]) == 200_000

    # Paused admin track falls back to playing guest, and all paused returns None
    now_playing.report_live(1, playing=False, artist="GONE.Fludd", title="КОД ГИАС")
    picked2 = now_playing.latest_live_for_tray({1})
    assert picked2 is not None
    assert picked2["title"] == "Guest Track"

    now_playing.report_live(2, playing=False, artist="Artist Guest", title="Guest Track")
    assert now_playing.latest_live_for_tray({1}) is None
    now_playing.clear_memory_state()
