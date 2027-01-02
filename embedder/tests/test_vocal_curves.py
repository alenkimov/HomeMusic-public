"""Unit tests for anti-aliased resampling, 3s MMS chunk overlap, monotonic Cyrillic map, and RDP sub-word curves."""

from __future__ import annotations

from types import SimpleNamespace

import numpy as np

from app.vocal import _resample_sinc
from app.vocal_align import WordStamp, align_lyrics, build_word_curve
from app.vocal_models import MMS_CHUNK_S, MMS_OVERLAP_S, MMS_SR, _mms_chunk_plan, mms_romanize_with_map


def test_resample_sinc_attenuates_11500hz_sibilant_and_preserves_voice_band():
    src_sr = 44100
    dst_sr = 16000
    t = np.arange(src_sr, dtype=np.float64) / src_sr

    # Pure 1 kHz voice-band tone should pass through near 0 dB gain.
    voice = np.sin(2.0 * np.pi * 1000.0 * t).astype(np.float32)
    voice_out = _resample_sinc(voice, src_sr, dst_sr)
    assert len(voice_out) == dst_sr
    in_rms = float(np.sqrt(np.mean(voice.astype(np.float64) ** 2)))
    out_rms = float(np.sqrt(np.mean(voice_out.astype(np.float64) ** 2)))
    assert abs(20.0 * np.log10(out_rms / in_rms)) < 0.5

    # High-frequency 11.5 kHz sibilant must be strongly attenuated (not folded onto 4.5 kHz).
    for freq in (11500.0, 11523.0):
        sibilant = np.sin(2.0 * np.pi * freq * t).astype(np.float32)
        sib_out = _resample_sinc(sibilant, src_sr, dst_sr)
        sib_rms = float(np.sqrt(np.mean(sib_out.astype(np.float64) ** 2)))
        atten_db = 20.0 * np.log10(max(sib_rms, 1e-12) / in_rms)
        assert atten_db < -40.0, f"{freq} Hz attenuated by only {atten_db:.1f} dB"

    # Degenerate paths stay safe.
    assert np.array_equal(_resample_sinc(voice, src_sr, src_sr), voice)
    assert len(_resample_sinc(np.zeros(0, dtype=np.float32), src_sr, dst_sr)) == 0


def test_mms_chunk_plan_three_second_overlap_continuity():
    assert MMS_OVERLAP_S == 3
    chunk = MMS_CHUNK_S * MMS_SR
    overlap = MMS_OVERLAP_S * MMS_SR
    half = overlap // 2

    for total_s in (60.0, 60.5, 125.0, 185.0):
        total = int(total_s * MMS_SR)
        plan = _mms_chunk_plan(total, chunk, overlap)
        assert plan
        cursor = 0
        for idx, (seg_start, seg_end, keep_start, keep_end) in enumerate(plan):
            abs_keep_start = seg_start + keep_start
            abs_keep_end = seg_start + keep_end
            assert abs_keep_start == cursor
            assert abs_keep_end > abs_keep_start
            if idx > 0:
                assert keep_start == half
            if idx < len(plan) - 1:
                assert seg_end - abs_keep_end == half
            cursor = abs_keep_end
        assert cursor == total

        # Every interior 60s / 120s / 180s seam stays strictly >= 1.5s away from chunk edges.
        for seam_s in (60, 120, 180):
            seam = seam_s * MMS_SR
            if seam + half <= total:
                covering = [
                    (seg_start, seg_end)
                    for seg_start, seg_end, keep_start, keep_end in plan
                    if seg_start + keep_start <= seam < seg_start + keep_end
                ]
                assert len(covering) == 1
                s0, s1 = covering[0]
                assert seam - s0 >= half
                assert s1 - seam >= half


def test_mms_romanize_with_map_cyrillic_monotonic():
    rom, cmap = mms_romanize_with_map("счастье")
    assert rom == "schast'e"
    assert cmap == [0, 1, 1, 2, 3, 4, 5, 6]
    assert cmap == sorted(cmap)

    # Skipped punctuation/symbols inside a word still keep indices strictly monotonic.
    rom_sym, cmap_sym = mms_romanize_with_map("сч!астье")
    assert rom_sym == "schast'e"
    assert cmap_sym == [0, 1, 1, 3, 4, 5, 6, 7]
    assert cmap_sym == sorted(cmap_sym)

    rom_yu, cmap_yu = mms_romanize_with_map("юла")
    assert rom_yu == "yula"
    assert cmap_yu == [0, 0, 1, 2]

    rom_en, cmap_en = mms_romanize_with_map("Don't!")
    assert rom_en == "don't"
    assert cmap_en == [0, 1, 2, 3, 4]

    rom_fr, cmap_fr = mms_romanize_with_map("café")
    assert rom_fr == "cafe"
    assert cmap_fr == [0, 1, 2, 3]

    assert mms_romanize_with_map("100%") == ("*", [])
    assert mms_romanize_with_map("...") == ("*", [])


def test_build_word_curve_rdp_threshold_and_bg_preservation():
    # Short words or words < 180ms never emit a curve.
    sp_short = [SimpleNamespace(start=0, end=5)]
    assert build_word_curve("a", [0], sp_short, 0, 500, 20.0) is None
    assert build_word_curve("hi", [0, 1], [SimpleNamespace(start=0, end=4), SimpleNamespace(start=4, end=8)], 0, 160, 20.0) is None

    # Nearly linear 4-char word over 400ms (max dev 20ms <= 80ms) omits curve.
    linear_spans = [
        SimpleNamespace(start=0, end=6),   # 120ms vs 100ms
        SimpleNamespace(start=6, end=11),  # 220ms vs 200ms
        SimpleNamespace(start=11, end=16), # 320ms vs 300ms
        SimpleNamespace(start=16, end=20), # 400ms vs 400ms
    ]
    assert build_word_curve("love", [0, 1, 2, 3], linear_spans, 0, 400, 20.0) is None

    # Held 'o' vowel over 1000ms (> 80ms deviation) emits strictly monotonic interior curve (<= 4 pts, 1..99).
    curved_spans = [
        SimpleNamespace(start=0, end=4),   # 0..80ms
        SimpleNamespace(start=4, end=42),  # 80..840ms
        SimpleNamespace(start=42, end=46), # 840..920ms
        SimpleNamespace(start=46, end=50), # 920..1000ms
    ]
    curve = build_word_curve("love", [0, 1, 2, 3], curved_spans, 0, 1000, 20.0)
    assert curve is not None
    assert 1 <= len(curve) <= 4
    prev_c, prev_t = 0, 0
    for c_pct, t_pct in curve:
        assert 1 <= c_pct <= 99 and 1 <= t_pct <= 99
        assert c_pct > prev_c and t_pct > prev_t
        prev_c, prev_t = c_pct, t_pct

    # align_lyrics keeps curves on both lead words and quieter trailing parenthesized backing phrase `(Yeah)`.
    sr = 16000
    t = np.arange(sr * 3, dtype=np.float32) / sr
    vocal = np.zeros_like(t)
    vocal[0 : int(1.6 * sr)] = 0.25 * np.sin(2.0 * np.pi * 440.0 * t[0 : int(1.6 * sr)])
    vocal[int(1.8 * sr) : int(2.6 * sr)] = 0.05 * np.sin(2.0 * np.pi * 440.0 * t[int(1.8 * sr) : int(2.6 * sr)])

    lines = ["my love (Yeah)"]
    whisper = [WordStamp("my", 0, 400), WordStamp("love", 400, 1400), WordStamp("yeah", 1800, 2600)]
    bg_curve = [[25, 8], [50, 82]]
    out = align_lyrics(
        lines,
        whisper,
        vocal_mono=vocal,
        sr=sr,
        forced_spans=[(0, 400), (400, 1400), (1800, 2600)],
        forced_curves=[None, curve, bg_curve],
    )
    assert len(out.aligned_lines) == 1
    row = out.aligned_lines[0]
    assert row["text"] == "my love"
    lead_words = row["words"]
    assert isinstance(lead_words, list)
    assert "curve" not in lead_words[0]
    assert lead_words[1]["curve"] == curve
    bg = row.get("bg")
    assert isinstance(bg, list) and len(bg) == 1
    assert bg[0]["text"] == "(Yeah)"
    assert bg[0]["words"][0]["curve"] == bg_curve
