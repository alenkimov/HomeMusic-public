"""Audio feature extraction: BPM via Beat This! (`final0`, GPU) with sub-bin NumPy fallback,
and musical key via a bias-free log-frequency harmonic chromagram with Faraldo `edma` profiles.

Runs on mono float32 audio (22050 Hz, ~60s from the middle of a track). When `EMBEDDER_MODEL=fake`
or the GPU is busy, BPM falls back to the offline sub-bin parabolic autocorrelation estimator so
unit tests and desktop gaming sessions never download weights or contend for the GPU.
"""

from __future__ import annotations

import asyncio
import gc
import importlib
import logging
import time

import numpy as np
from numpy.lib.stride_tricks import sliding_window_view

from .config import Settings
from .models import GpuBusy, ensure_gpu_idle, pick_device, trim_process_memory

log = logging.getLogger("embedder.features")

BEAT_CHECKPOINT = "final0"
_NOTE_NAMES = ("C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B")

# Faraldo et al. (2017) EDM-A key profiles (C, C#, D, ..., B).
_EDMA_MAJOR = np.array([1.00, 0.29, 0.50, 0.40, 0.60, 0.56, 0.32, 0.80, 0.31, 0.45, 0.42, 0.39], dtype=np.float64)
_EDMA_MINOR = np.array([1.00, 0.31, 0.44, 0.63, 0.35, 0.56, 0.31, 0.66, 0.54, 0.34, 0.60, 0.36], dtype=np.float64)

_MAJOR_NORM = (_EDMA_MAJOR - _EDMA_MAJOR.mean()) / np.linalg.norm(_EDMA_MAJOR - _EDMA_MAJOR.mean())
_MINOR_NORM = (_EDMA_MINOR - _EDMA_MINOR.mean()) / np.linalg.norm(_EDMA_MINOR - _EDMA_MINOR.mean())


def _stft_magnitude(wav: np.ndarray, *, n_fft: int = 2048, hop: int = 256) -> np.ndarray:
    """Return `(n_frames, n_fft // 2 + 1)` magnitude spectrogram."""
    n = len(wav)
    if n < n_fft:
        return np.zeros((0, n_fft // 2 + 1), dtype=np.float32)
    n_frames = 1 + (n - n_fft) // hop
    if n_frames < 8:
        return np.zeros((0, n_fft // 2 + 1), dtype=np.float32)
    stride = wav.strides[0]
    frames = np.lib.stride_tricks.as_strided(wav, shape=(n_frames, n_fft), strides=(hop * stride, stride))
    window = np.hanning(n_fft).astype(np.float32)
    spec = np.fft.rfft(frames * window[None, :], axis=1)
    return np.abs(spec).astype(np.float32)


def estimate_bpm(mag: np.ndarray, *, sr: int = 22050, hop: int = 256) -> int | None:
    """Estimate tempo in BPM (65..185) via spectral-flux autocorrelation with parabolic sub-bin interpolation."""
    if len(mag) < 64:
        return None
    log_mag = np.log1p(mag)
    flux = np.maximum(0.0, np.diff(log_mag, axis=0)).sum(axis=1).astype(np.float64)
    flux -= flux.mean()
    if float(np.std(flux)) < 1e-6:
        return None

    fps = sr / hop
    min_lag = max(4, round(fps * 60.0 / 185.0))
    max_lag = min(len(flux) // 2, round(fps * 60.0 / 65.0))
    if max_lag <= min_lag:
        return None

    n_fft = 1 << int(np.ceil(np.log2(len(flux) * 2)))
    f = np.fft.rfft(flux, n=n_fft)
    ac = np.fft.irfft(f * np.conj(f), n=n_fft)[: max_lag + 1]
    if ac[0] <= 1e-9:
        return None
    ac /= ac[0]

    best_score = -1e9
    best_lag = min_lag
    for lag in range(min_lag, max_lag + 1):
        bpm = 60.0 * fps / lag
        score = float(ac[lag])
        if lag * 2 <= max_lag:
            score += 0.35 * float(ac[lag * 2])
        prior = float(np.exp(-0.5 * ((np.log2(bpm / 118.0)) / 0.45) ** 2))
        weighted = score * (0.65 + 0.35 * prior)
        if weighted > best_score:
            best_score = weighted
            best_lag = lag

    if best_score <= 0.02:
        return None

    # Refine integer lag via 3-point quadratic interpolation so BPM avoids discrete autocorrelation buckets.
    refined_lag = float(best_lag)
    if min_lag < best_lag < max_lag:
        y0, y1, y2 = float(ac[best_lag - 1]), float(ac[best_lag]), float(ac[best_lag + 1])
        denom = y0 - 2.0 * y1 + y2
        if abs(denom) > 1e-12:
            delta = 0.5 * (y0 - y2) / denom
            if abs(delta) <= 0.5:
                refined_lag += delta
    return round(60.0 * fps / refined_lag)


def _bpm_from_beats(beats: np.ndarray) -> int | None:
    if len(beats) < 4:
        return None
    ibis = np.diff(np.sort(beats))
    ibis = ibis[(ibis > 0.2) & (ibis < 2.0)]
    if len(ibis) < 3:
        return None
    return round(60.0 / float(np.median(ibis)))


def estimate_key_from_wav(wav: np.ndarray, *, sr: int = 22050) -> str | None:
    """Estimate musical key (`C`, `Am`, `F#m`, ...) using a bias-free log-frequency harmonic chromagram + EDMA."""
    n_fft = 8192
    hop = 2048
    if len(wav) < n_fft:
        return None
    n_frames = 1 + (len(wav) - n_fft) // hop
    if n_frames < 4:
        return None

    stride = wav.strides[0]
    frames = np.lib.stride_tricks.as_strided(wav, shape=(n_frames, n_fft), strides=(hop * stride, stride))
    window = np.hanning(n_fft).astype(np.float32)
    spec = np.abs(np.fft.rfft(frames * window[None, :], axis=1))
    freqs = np.fft.rfftfreq(n_fft, d=1.0 / sr)
    max_bin = int(np.searchsorted(freqs, 2200.0)) + 2
    sub_spec = spec[:, :max_bin]

    # Time-axis median suppresses broadband drum transients while preserving sustained harmonic pitches.
    if len(sub_spec) >= 9:
        harm = np.median(sliding_window_view(sub_spec, 9, axis=0), axis=-1)
        avg_mag = harm.astype(np.float64).mean(axis=0)
    else:
        avg_mag = sub_spec.astype(np.float64).mean(axis=0)
    f_sub = freqs[: len(avg_mag)]
    if float(avg_mag.sum()) <= 1e-9:
        return None

    # Compensate global tuning deviation relative to A=440 Hz from the strongest mid-range peaks.
    peak_mask = (f_sub >= 110.0) & (f_sub <= 1760.0)
    fp, mp = f_sub[peak_mask], avg_mag[peak_mask]
    shift = 0.0
    if len(mp) >= 20 and float(mp.sum()) > 1e-9:
        top = np.argsort(mp)[-60:]
        mf = 69.0 + 12.0 * np.log2(fp[top] / 440.0)
        ang = 2.0 * np.pi * (mf - np.round(mf))
        wt = mp[top]
        shift = float(np.arctan2(np.sum(wt * np.sin(ang)), np.sum(wt * np.cos(ang))) / (2.0 * np.pi))

    # Sample uniformly at 12-TET semitones (C2..C7) to eliminate linear FFT bin-count bias per pitch class.
    midis = np.arange(36, 97, dtype=np.float64)
    semitone_freqs = 440.0 * (2.0 ** ((midis + shift - 69.0) / 12.0))
    vals = (
        0.5 * np.interp(semitone_freqs, f_sub, avg_mag)
        + 0.25 * np.interp(semitone_freqs * (2.0 ** (-0.12 / 12.0)), f_sub, avg_mag)
        + 0.25 * np.interp(semitone_freqs * (2.0 ** (0.12 / 12.0)), f_sub, avg_mag)
    )
    vals = np.log1p(vals * 10.0 / max(float(np.median(vals)), 1e-9))

    chroma = np.zeros(12, dtype=np.float64)
    for m, v in zip(midis, vals, strict=True):
        chroma[int(m) % 12] += v
    chroma -= chroma.mean()
    norm = float(np.linalg.norm(chroma))
    if norm < 1e-9:
        return None
    chroma /= norm

    best_corr = -2.0
    best_name: str | None = None
    for shift_i in range(12):
        rotated = np.roll(chroma, -shift_i)
        maj = float(rotated @ _MAJOR_NORM)
        if maj > best_corr:
            best_corr = maj
            best_name = _NOTE_NAMES[shift_i]
        mn = float(rotated @ _MINOR_NORM)
        if mn > best_corr:
            best_corr = mn
            best_name = f"{_NOTE_NAMES[shift_i]}m"
    return best_name if best_corr >= 0.25 else None


def extract_features(wav: np.ndarray, *, sr: int = 22050) -> tuple[int | None, str | None]:
    """Compute `(bpm, musical_key)` offline from a mono float32 waveform."""
    if len(wav) < sr * 4:
        return None, None
    mag = _stft_magnitude(wav, n_fft=2048, hop=256)
    return estimate_bpm(mag, sr=sr, hop=256), estimate_key_from_wav(wav, sr=sr)


class BeatEngine:
    """Lazy-loaded GPU `Beat This!` (`final0`) beat tracker with idle unload and offline NumPy fallback."""

    def __init__(self, settings: Settings) -> None:
        self.s = settings
        self.lock = asyncio.Lock()
        self._model = None
        self._device: str | None = None
        self._last_used = 0.0

    @property
    def is_loaded(self) -> bool:
        return self._model is not None

    def close(self) -> None:
        if self._model is not None:
            self._model = None
            gc.collect()
            if self._device == "cuda":
                torch = importlib.import_module("torch")
                torch.cuda.empty_cache()
            self._device = None
            trim_process_memory()
            log.info("beat tracker unloaded")

    async def unload(self) -> None:
        if not self.is_loaded:
            return
        async with self.lock:
            if self.is_loaded:
                await asyncio.to_thread(self.close)

    async def maybe_unload(self) -> None:
        if self.is_loaded and self.s.idle_unload_s > 0 and time.monotonic() - self._last_used > self.s.idle_unload_s:
            if not self.lock.locked():
                await self.unload()

    def _ensure_loaded(self):
        if self._model is not None:
            return self._model
        bt_inf = importlib.import_module("beat_this.inference")
        device = pick_device(self.s)
        log.info("loading Beat This! (%s) on %s", BEAT_CHECKPOINT, device)
        model = bt_inf.Audio2Beats(checkpoint_path=BEAT_CHECKPOINT, device=device, dbn=False)
        self._model = model
        self._device = device
        return model

    def _extract_sync(self, wav: np.ndarray, sr: int) -> tuple[int | None, str | None]:
        key = estimate_key_from_wav(wav, sr=sr)
        try:
            ensure_gpu_idle(self.s, check_min_free=not self.is_loaded, check_util=not self.is_loaded)
            model = self._ensure_loaded()
            beats, _downbeats = model(wav, sr)
            bpm = _bpm_from_beats(np.asarray(beats, dtype=np.float64))
            if bpm is not None:
                return bpm, key
        except (GpuBusy, ImportError, RuntimeError, OSError, ValueError) as exc:
            log.warning("Beat This! unavailable (%s), falling back to sub-bin DSP BPM", exc)
        mag = _stft_magnitude(wav, n_fft=2048, hop=256)
        return estimate_bpm(mag, sr=sr, hop=256), key

    async def extract(self, wav: np.ndarray, *, sr: int = 22050) -> tuple[int | None, str | None]:
        if len(wav) < sr * 4:
            return None, None
        if self.s.model == "fake":
            return await asyncio.to_thread(extract_features, wav, sr=sr)
        async with self.lock:
            self._last_used = time.monotonic()
            try:
                return await asyncio.to_thread(self._extract_sync, wav, sr)
            finally:
                self._last_used = time.monotonic()
