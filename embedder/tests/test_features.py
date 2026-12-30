"""Unit tests for sub-bin BPM estimation, bias-free harmonic key estimation, and BeatEngine fallbacks."""

from __future__ import annotations

import asyncio
from dataclasses import replace

import numpy as np
import pytest

from app.features import (
    _NOTE_NAMES,
    BeatEngine,
    _stft_magnitude,
    estimate_bpm,
    estimate_key_from_wav,
    extract_features,
)
from app.models import GpuBusy


def _click_track(bpm: float, duration_s: float = 20.0, sr: int = 22050) -> np.ndarray:
    wav = np.zeros(int(duration_s * sr), dtype=np.float32)
    interval = sr * 60.0 / bpm
    pos = 0.0
    click_len = int(0.025 * sr)
    env = np.exp(-np.arange(click_len, dtype=np.float32) / (0.004 * sr))
    click = np.sin(2.0 * np.pi * 1200.0 * np.arange(click_len, dtype=np.float32) / sr) * env
    while int(pos) + click_len < len(wav):
        i0 = int(pos)
        wav[i0 : i0 + click_len] += click
        pos += interval
    return wav


@pytest.mark.parametrize("target_bpm", [90, 120, 128, 150, 174])
def test_estimate_bpm_sub_bin_avoids_integer_lag_buckets(target_bpm: int) -> None:
    wav = _click_track(float(target_bpm), duration_s=24.0, sr=22050)
    mag = _stft_magnitude(wav, n_fft=2048, hop=256)
    got = estimate_bpm(mag, sr=22050, hop=256)
    assert got is not None
    assert abs(got - target_bpm) <= 1, f"expected ~{target_bpm}, got {got}"


def test_estimate_key_pure_triads_and_no_dm_collapse() -> None:
    sr = 22050
    t = np.arange(sr * 6, dtype=np.float32) / sr
    pure_errors: list[tuple[str, str | None]] = []
    for i in range(12):
        for minor in (False, True):
            name = _NOTE_NAMES[i] + ("m" if minor else "")
            f0 = 261.63 * (2.0 ** (i / 12.0))
            intervals = (0, 3, 7) if minor else (0, 4, 7)
            wav = np.zeros_like(t)
            for iv in intervals:
                wav += np.sin(2.0 * np.pi * f0 * (2.0 ** (iv / 12.0)) * t).astype(np.float32)
            pred = estimate_key_from_wav(wav, sr=sr)
            if pred != name:
                pure_errors.append((name, pred))
    assert len(pure_errors) <= 1, f"unexpected triad errors: {pure_errors}"

    # Verify bass-heavy synthetic chords aren't biased toward Dm (regression for the old rfft(2048) bin-count bug).
    seen: list[str | None] = []
    for i in range(12):
        f0 = 261.63 * (2.0 ** (i / 12.0))
        wav = np.zeros_like(t)
        for k, iv in enumerate((0, 4, 7)):
            gain = 0.6 if k == 0 else 0.25
            base = f0 * (0.5 if k == 0 else 1.0) * (2.0 ** (iv / 12.0))
            for h in range(1, 5):
                wav += (gain / h * np.sin(2.0 * np.pi * base * h * t)).astype(np.float32)
        seen.append(estimate_key_from_wav(wav, sr=sr))
    assert seen.count("Dm") <= 1
    assert len(set(seen)) >= 10


def test_beat_engine_fake_mode_and_gpu_busy_fallback(settings, monkeypatch) -> None:
    wav = _click_track(120.0, duration_s=12.0, sr=22050)
    fake_eng = BeatEngine(replace(settings, model="fake"))
    bpm, _key = asyncio.run(fake_eng.extract(wav, sr=22050))
    assert bpm is not None and abs(bpm - 120) <= 1
    assert not fake_eng.is_loaded

    def busy_guard(*_args, **_kwargs) -> None:
        raise GpuBusy("GPU busy")

    monkeypatch.setattr("app.features.ensure_gpu_idle", busy_guard)
    real_eng = BeatEngine(replace(settings, model="muq-mulan", device="auto"))
    bpm2, key2 = asyncio.run(real_eng.extract(wav, sr=22050))
    assert (bpm2, key2) == extract_features(wav, sr=22050)
    assert not real_eng.is_loaded
