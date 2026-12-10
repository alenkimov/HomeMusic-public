"""Unit tests for phoneme forced-alignment integration and MMS romanization (CPU-only, no model weights)."""

from __future__ import annotations

import numpy as np

from app.vocal import WordStamp, align_lyrics, whisper_match_ratio
from app.vocal_models import mms_romanize


def test_mms_romanize_multilingual():
    assert mms_romanize("Привет") == "privet"
    assert mms_romanize("Don't!") == "don't"
    assert mms_romanize("café") == "cafe"
    assert mms_romanize("100%") == "*"
    assert mms_romanize("...") == "*"


def test_align_lyrics_prefers_forced_spans_when_match_confirmed():
    lines = ["hello, world!", "singing loud"]
    whisper = [
        WordStamp(w="hello", start_ms=100, end_ms=500),
        WordStamp(w="world", start_ms=600, end_ms=900),
        WordStamp(w="singing", start_ms=1200, end_ms=1700),
        WordStamp(w="loud", start_ms=1800, end_ms=2200),
    ]
    assert whisper_match_ratio(lines, whisper) == 1.0

    forced = [(120, 440), (460, 820), (1250, 1610), (1630, 2050)]
    out = align_lyrics(
        lines,
        whisper,
        existing_line_starts_ms=[20, 1150],
        vocal_mono=np.zeros(16000 * 3, dtype=np.float32),
        forced_spans=forced,
    )
    assert out.match_ratio == 1.0
    assert out.forced_aligned is True
    assert len(out.aligned_lines) == 2
    first_words = out.aligned_lines[0]["words"]
    assert isinstance(first_words, list)
    assert first_words[0] == {"t": 120, "end": 440, "text": "hello, "}
    assert first_words[1] == {"t": 460, "end": 820, "text": "world!"}
    assert "".join(w["text"] for w in first_words) == "hello, world!"

    # Wrong lyrics (< 0.35 match) must ignore forced spans and return empty aligned_lines.
    wrong = align_lyrics(["completely different words here"], whisper, forced_spans=[(10, 50)] * 4)
    assert wrong.match_ratio is not None and wrong.match_ratio < 0.1
    assert wrong.aligned_lines == []
    assert wrong.forced_aligned is False


def test_align_lyrics_distinguishes_constant_shift_from_non_uniform_drift():
    lines = ["line one", "line two", "line three", "line four", "line five"]
    whisper = [
        WordStamp(w=tok, start_ms=(li + 1) * 2000 + wi * 300, end_ms=(li + 1) * 2000 + wi * 300 + 250)
        for li, line in enumerate(lines)
        for wi, tok in enumerate(line.split())
    ]
    # Constant +1500ms shift (actual audio is 1.5s later than LRC timestamps).
    shifted = align_lyrics(lines, whisper, existing_line_starts_ms=[500, 2500, 4500, 6500, 8500])
    assert shifted.suggested_offset_ms == 1500
    assert shifted.offset_iqr_ms == 0

    # Non-uniform / drifting timestamps (starts early, ends far behind).
    drifting = align_lyrics(lines, whisper, existing_line_starts_ms=[2000, 3500, 4000, 4200, 4500])
    assert drifting.offset_iqr_ms is not None
    assert drifting.offset_iqr_ms >= 2000
