"""Lightweight DSP audio feature extraction (BPM and musical key) using numpy.

Runs on mono float32 audio (22050 Hz, ~60s from the middle of a track) without any extra dependencies beyond numpy.
"""

from __future__ import annotations

import numpy as np

# Krumhansl-Schmuckler key profiles (C, C#, D, ..., B).
_MAJOR_PROFILE = np.array([6.35, 2.23, 3.48, 2.33, 4.38, 4.09, 2.52, 5.19, 2.39, 3.66, 2.29, 2.88], dtype=np.float64)
_MINOR_PROFILE = np.array([6.33, 2.68, 3.52, 5.38, 2.60, 3.53, 2.54, 4.75, 3.98, 2.69, 3.34, 3.17], dtype=np.float64)
_NOTE_NAMES = ("C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B")

_MAJOR_NORM = (_MAJOR_PROFILE - _MAJOR_PROFILE.mean()) / np.linalg.norm(_MAJOR_PROFILE - _MAJOR_PROFILE.mean())
_MINOR_NORM = (_MINOR_PROFILE - _MINOR_PROFILE.mean()) / np.linalg.norm(_MINOR_PROFILE - _MINOR_PROFILE.mean())


def _stft_magnitude(wav: np.ndarray, *, n_fft: int = 2048, hop: int = 512) -> np.ndarray:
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


def estimate_bpm(mag: np.ndarray, *, sr: int = 22050, hop: int = 512) -> int | None:
    """Estimate tempo in BPM (65..185) via spectral-flux onset autocorrelation with a gentle ~120 BPM octave prior."""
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

    # Fast autocorrelation via FFT.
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
        # Include harmonic support (2x lag) and a mild Gaussian preference around 118 BPM to avoid half/double flips.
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
    return round(60.0 * fps / best_lag)


def estimate_key(mag: np.ndarray, *, sr: int = 22050, n_fft: int = 2048) -> str | None:
    """Estimate musical key (`C`, `Am`, `F#m`, ...) via a 12-bin chromagram + Krumhansl-Schmuckler correlation."""
    if len(mag) < 16:
        return None
    power = (mag.astype(np.float64) ** 2).mean(axis=0)
    freqs = np.fft.rfftfreq(n_fft, d=1.0 / sr)
    valid = (freqs >= 65.0) & (freqs <= 2093.0)
    if not np.any(valid):
        return None
    f_sel = freqs[valid]
    p_sel = power[valid]
    if float(p_sel.sum()) <= 1e-9:
        return None

    midi = np.round(69.0 + 12.0 * np.log2(f_sel / 440.0)).astype(np.int64)
    pitch_class = midi % 12
    chroma = np.bincount(pitch_class, weights=p_sel, minlength=12).astype(np.float64)
    chroma -= chroma.mean()
    norm = float(np.linalg.norm(chroma))
    if norm < 1e-9:
        return None
    chroma /= norm

    best_corr = -2.0
    best_name: str | None = None
    for shift in range(12):
        rotated = np.roll(chroma, -shift)
        maj = float(rotated @ _MAJOR_NORM)
        if maj > best_corr:
            best_corr = maj
            best_name = _NOTE_NAMES[shift]
        mn = float(rotated @ _MINOR_NORM)
        if mn > best_corr:
            best_corr = mn
            best_name = f"{_NOTE_NAMES[shift]}m"
    return best_name if best_corr >= 0.25 else None


def extract_features(wav: np.ndarray, *, sr: int = 22050) -> tuple[int | None, str | None]:
    """Compute `(bpm, musical_key)` from a mono float32 waveform."""
    if len(wav) < sr * 4:
        return None, None
    mag = _stft_magnitude(wav, n_fft=2048, hop=512)
    return estimate_bpm(mag, sr=sr, hop=512), estimate_key(mag, sr=sr, n_fft=2048)
