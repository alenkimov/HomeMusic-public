"""GPU vocal queue priority, windowed censor stamps, and pause-proof active ETA pace."""

from __future__ import annotations

from datetime import datetime, timedelta

from app.models.lyrics import Lyrics
from app.tidy.audio_status import compute_active_pace
from app.vocal_queue import extract_censor_windows, extract_watch_words


def test_extract_censor_windows_respects_offset_and_skips_manual():
    lines_json = [
        {
            "t": 10_000,
            "text": "hello fuck world",
            "words": [
                {"t": 10_000, "end": 10_400, "text": "hello "},
                {"t": 10_500, "end": 10_900, "text": "fuck "},
                {"t": 11_000, "end": 11_400, "text": "world"},
            ],
        }
    ]
    watch = extract_watch_words(["hello fuck world"])
    assert "fuck" in watch

    word_lyr = Lyrics(track_id=1, kind="word", source="musixmatch", offset_ms=500, lines_json=lines_json)
    windows = extract_censor_windows(word_lyr, watch)
    assert windows == [{"t": 11_000, "end": 11_400, "text": "fuck"}]

    # Manual lyrics still get full alignment instead of skipping Whisper/MMS.
    manual_lyr = Lyrics(track_id=1, kind="word", source="manual", offset_ms=0, lines_json=lines_json)
    assert extract_censor_windows(manual_lyr, watch) is None

    # Line-only synced lyrics don't have word timestamps -> full pass.
    synced_lyr = Lyrics(track_id=1, kind="synced", source="lrclib", offset_ms=0, lines_json=lines_json)
    assert extract_censor_windows(synced_lyr, watch) is None


def test_compute_active_pace_ignores_long_game_pauses():
    t0 = datetime(2026, 12, 16, 10, 0, 0)
    # 3 tracks at 20s each, then a 2-hour game pause, then 3 tracks at 20s each.
    timestamps = [
        t0,
        t0 + timedelta(seconds=20),
        t0 + timedelta(seconds=40),
        t0 + timedelta(hours=2, seconds=40),
        t0 + timedelta(hours=2, seconds=60),
        t0 + timedelta(hours=2, seconds=80),
    ]
    rate, eta_min = compute_active_pace(timestamps, remaining=180)
    assert rate == 180.0
    assert eta_min == 60  # 180 tracks at 180/hr = 60 min (not inflated by the 2-hour pause!)

    # Only pauses (no active pairs) -> returns (None, None) instead of bogus multi-week ETA.
    paused_only = [t0, t0 + timedelta(hours=1), t0 + timedelta(hours=2)]
    assert compute_active_pace(paused_only, remaining=500) == (None, None)
