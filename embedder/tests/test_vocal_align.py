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
    assert len(out.aligned_lines) == 2
    first_words = out.aligned_lines[0]["words"]
    assert isinstance(first_words, list)
    assert first_words[0] == {"t": 120, "end": 440, "text": "hello, "}
    assert first_words[1] == {"t": 460, "end": 820, "text": "world!"}
    assert "".join(w["text"] for w in first_words) == "hello, world!"

    # Wrong lyrics (< 0.35 match) must ignore forced spans and return empty aligned_lines.
    wrong = align_lyrics(["completely different words here"], whisper, forced_spans=[(10, 50)] * 4)
    assert wrong.match_ratio == 0.0
    assert wrong.aligned_lines == []
