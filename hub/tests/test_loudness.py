"""Tests for EBU R128 loudness and silence boundary parser."""

from __future__ import annotations

from app.library.loudness import parse_loudness_stderr


SAMPLE_STDERR = """
Input #0, mp3, from 'song.mp3':
  Duration: 00:03:20.50, start: 0.025057, bitrate: 320 kb/s
[silencedetect @ 0x1] silence_start: 0
[silencedetect @ 0x1] silence_end: 1.42 | silence_duration: 1.42
[silencedetect @ 0x1] silence_start: 92.10
[silencedetect @ 0x1] silence_end: 93.00 | silence_duration: 0.90
[silencedetect @ 0x1] silence_start: 196.80
[silencedetect @ 0x1] silence_end: 200.50 | silence_duration: 3.70
[Parsed_ebur128_0 @ 0x2] Summary:

  Integrated loudness:
    I:         -8.4 LUFS
    Threshold: -18.5 LUFS

  Loudness range:
    LRA:         6.2 LU
    Threshold: -28.5 LUFS
    LRA low:   -12.1 LUFS
    LRA high:   -5.9 LUFS

  Sample peak:
    Peak:       -0.3 dBFS
"""


def test_parse_loudness_and_silence_boundaries():
    info = parse_loudness_stderr(SAMPLE_STDERR)
    assert info.loudness_lufs == -8.4
    assert info.sample_peak is not None
    assert abs(info.sample_peak - 0.9661) < 0.001
    assert info.music_start_ms == 1420
    assert info.music_end_ms == 196800


def test_parse_loudness_no_edge_silence():
    stderr = """
  Duration: 00:02:00.00, start: 0.0, bitrate: 320 kb/s
[silencedetect @ 0x1] silence_start: 45.0
[silencedetect @ 0x1] silence_end: 46.2 | silence_duration: 1.2
[Parsed_ebur128_0 @ 0x2] Summary:
  Integrated loudness:
    I:         -14.0 LUFS
  Sample peak:
    Peak:       -1.0 dBFS
"""
    info = parse_loudness_stderr(stderr)
    assert info.loudness_lufs == -14.0
    assert info.music_start_ms == 0
    assert info.music_end_ms == 120000


def test_parse_loudness_caps_excessive_ambient_trim():
    stderr = """
  Duration: 00:01:00.00, start: 0.0, bitrate: 320 kb/s
[silencedetect @ 0x1] silence_start: 0
[silencedetect @ 0x1] silence_end: 30.0 | silence_duration: 30.0
"""
    info = parse_loudness_stderr(stderr)
    # 30s > 35% of 60s -> safety cap keeps start at 0
    assert info.music_start_ms == 0
    assert info.music_end_ms == 60000


def test_parse_loudness_open_trailing_silence():
    stderr = """
  Duration: 00:03:00.00, start: 0.0, bitrate: 320 kb/s
[silencedetect @ 0x1] silence_start: 175.5
"""
    info = parse_loudness_stderr(stderr)
    assert info.music_start_ms == 0
    assert info.music_end_ms == 175500
