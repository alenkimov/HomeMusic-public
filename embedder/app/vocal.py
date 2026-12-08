"""GPU vocal intelligence inside `embedder`:
1. Vocal stem separation via `torchaudio.pipelines.HDEMUCS_HIGH_MUSDB_PLUS` (batched fp16 autocast on CUDA).
2. Word-level speech recognition via `faster-whisper` (`CTranslate2` `large-v3-turbo`, `BatchedInferencePipeline` + VAD).
3. Monotonic alignment of known lyrics onto word timestamps (`lyrics_match_ratio`, `suggested_offset_ms`, `word` lines).
4. Audio censorship detection on the isolated vocal stem (muted/silenced words and ~1 kHz bleep tones).

Respects the same GPU VRAM guard (`pick_device` / `nvidia-smi`) and unloads models on idle. When `EMBEDDER_MODEL=fake`,
runs a fast deterministic fake pipeline so unit tests require no model downloads or GPU.
"""

from __future__ import annotations

import asyncio
import contextlib
import difflib
import gc
import importlib
import logging
import re
import time
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from .audio import AudioError, _run
from .config import Settings
from .models import GpuBusy, _drop_page_cache, ensure_gpu_idle, gpu_status, own_gpu_mb, pick_device

log = logging.getLogger("embedder.vocal")

DEMUCS_SR = 44100
DEMUCS_BATCH_CUDA = 8
WHISPER_SR = 16000
WHISPER_BATCH_CUDA = 16
MAX_VOCAL_SECONDS = 600.0  # cap at 10 minutes per track
WHISPER_MODEL = "turbo"  # faster-whisper large-v3-turbo (CTranslate2)
VOCAL_RATIO_INSTRUMENTAL = 0.04
UTIL_CHECK_INTERVAL_S = 15.0

_WORD_RE = re.compile(r"[\w']+", re.UNICODE)


@dataclass(frozen=True)
class WordStamp:
    w: str
    start_ms: int
    end_ms: int


@dataclass(frozen=True)
class CensorHit:
    at_ms: int
    end_ms: int
    word: str
    kind: str  # "mute" | "bleep"
    confidence: float


@dataclass(frozen=True)
class AlignmentOut:
    match_ratio: float | None
    suggested_offset_ms: int | None
    aligned_lines: list[dict[str, object]]
    censor_hits: list[CensorHit]


@dataclass(frozen=True)
class VocalResult:
    vocal_ratio: float
    language: str | None
    words: list[WordStamp]
    alignment: AlignmentOut


def _norm_word(word: str) -> str:
    return word.casefold().replace("ё", "е").strip("'")


def _tokenize_line(line: str) -> list[str]:
    return [m.group(0) for m in _WORD_RE.finditer(line)]


async def decode_stereo(path: Path, *, sr: int = DEMUCS_SR, max_s: float = MAX_VOCAL_SECONDS) -> np.ndarray:
    """Decode up to `max_s` seconds as `(2, samples)` float32 stereo for HDEMUCS."""
    code, out, err = await _run(
        "ffmpeg", "-nostdin", "-v", "error", "-t", f"{max_s:.2f}", "-i", str(path),
        "-vn", "-ac", "2", "-ar", str(sr), "-f", "f32le", "-",
    )
    if code != 0:
        raise AudioError(f"stereo decode failed: {err.decode(errors='replace').strip()[-300:]}")
    raw = np.frombuffer(out, dtype=np.float32)
    n = (len(raw) // 2) * 2
    if n < sr * 2:
        raise AudioError("too short for vocal analysis")
    return raw[:n].reshape(-1, 2).T.copy()


def _resample_linear(mono: np.ndarray, src_sr: int, dst_sr: int) -> np.ndarray:
    if src_sr == dst_sr or len(mono) == 0:
        return mono.astype(np.float32, copy=False)
    dst_len = max(1, round(len(mono) * dst_sr / src_sr))
    xp = np.linspace(0.0, 1.0, len(mono), endpoint=False)
    x = np.linspace(0.0, 1.0, dst_len, endpoint=False)
    return np.interp(x, xp, mono).astype(np.float32)


def _compute_vocal_ratio(mix_mono: np.ndarray, vocal_mono: np.ndarray) -> float:
    """Estimate vocal prominence (0..1) from RMS ratio between isolated vocal stem and full mix."""
    mix_rms = float(np.sqrt(np.mean(mix_mono.astype(np.float64) ** 2)))
    voc_rms = float(np.sqrt(np.mean(vocal_mono.astype(np.float64) ** 2)))
    if mix_rms < 1e-6:
        return 0.0
    return round(min(1.0, voc_rms / mix_rms), 4)


def _detect_bleep(segment: np.ndarray, sr: int) -> bool:
    """True when a short vocal window is dominated by a narrowband ~700..1600 Hz censor bleep tone."""
    if len(segment) < 256:
        return False
    rms = float(np.sqrt(np.mean(segment.astype(np.float64) ** 2)))
    if rms < 0.015:
        return False
    win = segment * np.hanning(len(segment))
    power = np.abs(np.fft.rfft(win)) ** 2
    total = float(power.sum())
    if total <= 1e-9:
        return False
    freqs = np.fft.rfftfreq(len(win), d=1.0 / sr)
    peak_idx = int(np.argmax(power))
    peak_freq = float(freqs[peak_idx])
    if not (700.0 <= peak_freq <= 1650.0):
        return False
    band = (freqs >= peak_freq - 60.0) & (freqs <= peak_freq + 60.0)
    return float(power[band].sum()) / total >= 0.65


def detect_censor_hits(
    vocal_mono: np.ndarray,
    sr: int,
    aligned_lines: list[dict[str, object]],
    watch_words: set[str],
) -> list[CensorHit]:
    """Inspect vocal stem energy and spectrum at expected timestamps of watched (profane) words."""
    if len(vocal_mono) < sr or not aligned_lines or not watch_words:
        return []
    hits: list[CensorHit] = []
    n_samples = len(vocal_mono)
    for line in aligned_lines:
        words = line.get("words")
        if not isinstance(words, list):
            continue
        for entry in words:
            if not isinstance(entry, dict):
                continue
            w = str(entry.get("text") or entry.get("w") or "")
            if _norm_word(w) not in watch_words:
                continue
            start_ms = int(entry.get("t") or 0)
            end_ms = int(entry.get("end") or start_ms + 300)
            if end_ms <= start_ms:
                end_ms = start_ms + 250
            s0 = max(0, int(start_ms * sr / 1000))
            s1 = min(n_samples, int(end_ms * sr / 1000))
            if s1 - s0 < int(0.08 * sr):
                continue
            seg = vocal_mono[s0:s1]
            # Context window: 2.0s before and after, excluding the word itself.
            c0 = max(0, s0 - 2 * sr)
            c1 = min(n_samples, s1 + 2 * sr)
            ctx_parts = [p for p in (vocal_mono[c0:s0], vocal_mono[s1:c1]) if len(p) > 0]
            if not ctx_parts:
                continue
            ctx = np.concatenate(ctx_parts)
            ctx_rms = float(np.sqrt(np.mean(ctx.astype(np.float64) ** 2)))
            seg_rms = float(np.sqrt(np.mean(seg.astype(np.float64) ** 2)))
            if _detect_bleep(seg, sr):
                hits.append(CensorHit(at_ms=start_ms, end_ms=end_ms, word=w, kind="bleep", confidence=0.9))
            elif ctx_rms >= 0.015 and seg_rms < ctx_rms * 0.18:
                conf = round(max(0.5, min(0.98, 1.0 - seg_rms / max(ctx_rms * 0.25, 1e-6))), 2)
                hits.append(CensorHit(at_ms=start_ms, end_ms=end_ms, word=w, kind="mute", confidence=conf))
    return hits


def align_lyrics(
    lyrics_lines: list[str],
    whisper_words: list[WordStamp],
    *,
    existing_line_starts_ms: list[int] | None = None,
    vocal_mono: np.ndarray | None = None,
    sr: int = WHISPER_SR,
    watch_words: set[str] | None = None,
) -> AlignmentOut:
    """Align known `lyrics_lines` onto `whisper_words`, returning match ratio, median timing offset, word-level
    lines, and any audio censor-cut detections."""
    if not lyrics_lines or not whisper_words:
        return AlignmentOut(match_ratio=0.0 if lyrics_lines else None, suggested_offset_ms=None,
                            aligned_lines=[], censor_hits=[])

    # Flatten lyric tokens with (line_index, word_index_in_line, raw_word, norm_word).
    lyric_tokens: list[tuple[int, int, str, str]] = []
    line_tokens: list[list[str]] = []
    for li, raw_line in enumerate(lyrics_lines):
        toks = _tokenize_line(raw_line)
        line_tokens.append(toks)
        for wi, tok in enumerate(toks):
            lyric_tokens.append((li, wi, tok, _norm_word(tok)))

    if not lyric_tokens:
        return AlignmentOut(match_ratio=None, suggested_offset_ms=None, aligned_lines=[], censor_hits=[])

    w_norms = [_norm_word(w.w) for w in whisper_words]
    l_norms = [t[3] for t in lyric_tokens]

    matcher = difflib.SequenceMatcher(a=l_norms, b=w_norms, autojunk=False)
    matched: dict[int, WordStamp] = {}
    for block in matcher.get_matching_blocks():
        for k in range(block.size):
            matched[block.a + k] = whisper_words[block.b + k]

    match_ratio = round(len(matched) / len(lyric_tokens), 4)

    # Interpolate timestamps for unmatched words between matched anchors so every word gets a smooth timestamp.
    anchors = sorted(matched)
    stamped: list[tuple[int, int]] = []
    if anchors:
        for idx in range(len(lyric_tokens)):
            if idx in matched:
                stamped.append((matched[idx].start_ms, matched[idx].end_ms))
                continue
            prev_a = max((a for a in anchors if a < idx), default=None)
            next_a = min((a for a in anchors if a > idx), default=None)
            if prev_a is not None and next_a is not None:
                frac = (idx - prev_a) / (next_a - prev_a)
                t0 = matched[prev_a].end_ms
                t1 = max(t0 + 100, matched[next_a].start_ms)
                start = round(t0 + frac * (t1 - t0))
                step = max(120, round((t1 - t0) / max(1, next_a - prev_a)))
                stamped.append((start, start + step))
            elif next_a is not None:
                gap = (next_a - idx) * 280
                start = max(0, matched[next_a].start_ms - gap)
                stamped.append((start, start + 260))
            elif prev_a is not None:
                gap = (idx - prev_a) * 280
                start = matched[prev_a].end_ms + gap - 280
                stamped.append((start, start + 260))
            else:
                stamped.append((0, 260))

    aligned_lines: list[dict[str, object]] = []
    offsets: list[int] = []
    if anchors:
        by_line: dict[int, list[dict[str, object]]] = {}
        line_first_ms: dict[int, int] = {}
        line_anchored: set[int] = set()
        for idx, (li, _wi, tok, _norm) in enumerate(lyric_tokens):
            start_ms, end_ms = stamped[idx]
            by_line.setdefault(li, []).append({"t": start_ms, "end": max(start_ms + 80, end_ms), "text": tok})
            line_first_ms.setdefault(li, start_ms)
            if idx in matched:
                line_anchored.add(li)
        for li, raw_line in enumerate(lyrics_lines):
            words_list = by_line.get(li)
            if not words_list:
                continue
            line_start = line_first_ms[li]
            aligned_lines.append({"t": line_start, "text": raw_line, "words": words_list})
            if existing_line_starts_ms and li < len(existing_line_starts_ms) and li in line_anchored:
                offsets.append(line_start - existing_line_starts_ms[li])

    suggested_offset_ms: int | None = None
    if len(offsets) >= 4:
        med = round(float(np.median(np.array(offsets, dtype=np.float64))))
        if abs(med) <= 15_000:
            suggested_offset_ms = med

    censor_hits = (
        detect_censor_hits(vocal_mono, sr, aligned_lines, {_norm_word(w) for w in watch_words})
        if vocal_mono is not None and watch_words and match_ratio >= 0.35
        else []
    )
    return AlignmentOut(
        match_ratio=match_ratio,
        suggested_offset_ms=suggested_offset_ms,
        aligned_lines=aligned_lines if match_ratio >= 0.35 else [],
        censor_hits=censor_hits,
    )


class VocalEngine:
    """Lazy-loaded GPU vocal separation + faster-whisper ASR engine with idle VRAM unloading."""

    def __init__(self, settings: Settings) -> None:
        self.s = settings
        self.lock = asyncio.Lock()
        self._demucs = None
        self._whisper_model = None
        self._whisper = None
        self._device: str | None = None
        self._last_used = 0.0
        self._last_util_check = 0.0
        self._baseline_other_mb: int | None = None
        self._ct2_vram_mb = 0
        self._ct2_calibrated = False

    @property
    def is_loaded(self) -> bool:
        return self._demucs is not None or self._whisper is not None

    def close(self) -> None:
        if self._demucs is not None or self._whisper is not None or self._whisper_model is not None:
            self._demucs = None
            self._whisper = None
            self._whisper_model = None
            self._ct2_vram_mb = 0
            self._ct2_calibrated = False
            self._baseline_other_mb = None
            gc.collect()
            if self._device == "cuda":
                torch = importlib.import_module("torch")
                torch.cuda.empty_cache()
            self._device = None
            log.info("vocal models unloaded")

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

    def _ensure_loaded(self) -> tuple[object, object, str]:
        if self._demucs is not None and self._whisper is not None and self._device is not None:
            return self._demucs, self._whisper, self._device
        ta_pipes = importlib.import_module("torchaudio.pipelines")
        fw = importlib.import_module("faster_whisper")

        device = pick_device(self.s)
        compute_type = "float16" if device == "cuda" else "int8"
        st_before_all = gpu_status() if device == "cuda" else None
        if st_before_all is not None:
            self._baseline_other_mb = max(0, st_before_all.used_mb - own_gpu_mb())
        log.info("loading HDEMUCS + faster-whisper (%s, %s) on %s", WHISPER_MODEL, compute_type, device)
        demucs = ta_pipes.HDEMUCS_HIGH_MUSDB_PLUS.get_model().to(device).eval()
        st_before_ct2 = gpu_status() if device == "cuda" else None
        whisper_model = fw.WhisperModel(
            WHISPER_MODEL,
            device=device,
            compute_type=compute_type,
            download_root=str(self.s.models_dir / "hf"),
        )
        asr = fw.BatchedInferencePipeline(model=whisper_model)
        st_after_ct2 = gpu_status() if device == "cuda" else None
        if st_before_ct2 is not None and st_after_ct2 is not None:
            self._ct2_vram_mb = max(0, st_after_ct2.used_mb - st_before_ct2.used_mb)
        self._ct2_calibrated = False
        # Drop checkpoint file pages from host page cache once weights reside on GPU.
        for base in (self.s.models_dir / "hf", self.s.models_dir / "torch"):
            if base.is_dir():
                for p in base.rglob("*"):
                    if p.is_file() and p.suffix in (".safetensors", ".bin", ".pt"):
                        _drop_page_cache(str(p))
        self._demucs, self._whisper_model, self._whisper, self._device = demucs, whisper_model, asr, device
        return demucs, asr, device

    def _separate_vocals_sync(self, stereo: np.ndarray, demucs, device: str) -> np.ndarray:
        """Batched HDEMUCS vocal separation (10s windows, 1s overlap, fp16 autocast on CUDA)."""
        torch = importlib.import_module("torch")

        n = stereo.shape[1]
        chunk = DEMUCS_SR * 10
        overlap = DEMUCS_SR * 1
        step = chunk - overlap
        out = np.zeros(n, dtype=np.float32)
        weight = np.zeros(n, dtype=np.float32)
        fade = np.linspace(0.0, 1.0, overlap, dtype=np.float32)

        windows: list[tuple[int, int, int, np.ndarray]] = []
        for pos in range(0, n, step):
            end = min(n, pos + chunk)
            seg = stereo[:, pos:end]
            seg_len = seg.shape[1]
            if seg_len < chunk:
                padded = np.zeros((2, chunk), dtype=np.float32)
                padded[:, :seg_len] = seg
            else:
                padded = seg
            windows.append((pos, end, seg_len, padded))

        batch_size = DEMUCS_BATCH_CUDA if device == "cuda" else 1
        amp_ctx = (
            torch.autocast(device_type="cuda", dtype=torch.float16)
            if device == "cuda"
            else contextlib.nullcontext()
        )
        with torch.inference_mode():
            for i in range(0, len(windows), batch_size):
                batch = windows[i : i + batch_size]
                arr = np.stack([w[3] for w in batch], axis=0)
                x = torch.from_numpy(arr).to(device, non_blocking=(device == "cuda"))
                ref = x.mean(dim=1, keepdim=True)
                mean = ref.mean(dim=-1, keepdim=True)
                std = ref.std(dim=-1, keepdim=True).clamp_min(1e-5)
                x_norm = (x - mean) / std
                with amp_ctx:
                    sources = demucs(x_norm)
                sources = sources.float() * std[:, None, :, :] + mean[:, None, :, :]
                # HDEMUCS source order: [drums, bass, other, vocals]
                vocals_batch = sources[:, 3, :, :].mean(dim=1).cpu().numpy()
                for (pos, end, seg_len, _), vocals_full in zip(batch, vocals_batch, strict=True):
                    vocals = vocals_full[:seg_len]
                    w = np.ones(seg_len, dtype=np.float32)
                    if pos > 0 and seg_len > overlap:
                        w[:overlap] = fade
                    if end < n and seg_len > overlap:
                        w[-overlap:] = fade[::-1]
                    out[pos:end] += vocals * w
                    weight[pos:end] += w
        return out / np.maximum(weight, 1e-6)

    def _transcribe_sync(self, vocal_16k: np.ndarray, asr, language: str | None) -> tuple[list[WordStamp], str | None]:
        lang_arg = language if language in ("ru", "en", "ja", "uk", "ko", "zh", "de", "fr", "es", "it") else None
        batch_size = WHISPER_BATCH_CUDA if self._device == "cuda" else 4
        segments, info = asr.transcribe(
            vocal_16k,
            batch_size=batch_size,
            language=lang_arg,
            task="transcribe",
            word_timestamps=True,
            vad_filter=True,
            vad_parameters={"min_silence_duration_ms": 500},
            condition_on_previous_text=False,
        )
        words: list[WordStamp] = []
        for seg in segments:
            seg_words = getattr(seg, "words", None) or []
            if seg_words:
                for sw in seg_words:
                    toks = _tokenize_line(str(getattr(sw, "word", "") or ""))
                    if not toks:
                        continue
                    s_ms = max(0, round(float(sw.start) * 1000))
                    e_ms = max(s_ms + 60, round(float(sw.end) * 1000))
                    if len(toks) == 1:
                        words.append(WordStamp(w=toks[0], start_ms=s_ms, end_ms=e_ms))
                    else:
                        self._append_distributed(words, toks, s_ms, e_ms)
                continue
            toks = _tokenize_line(str(getattr(seg, "text", "") or ""))
            if not toks:
                continue
            s_ms = max(0, round(float(seg.start) * 1000))
            e_ms = max(s_ms + len(toks) * 80, round(float(seg.end) * 1000))
            self._append_distributed(words, toks, s_ms, e_ms)
        detected = lang_arg or (getattr(info, "language", None) or None)
        return words, detected

    @staticmethod
    def _append_distributed(words: list[WordStamp], toks: list[str], start_ms: int, end_ms: int) -> None:
        weights = [max(1, len(tok)) for tok in toks]
        total_w = sum(weights)
        span_ms = max(len(toks) * 60, end_ms - start_ms)
        cursor = start_ms
        for idx, (tok, w) in enumerate(zip(toks, weights, strict=True)):
            w_end = end_ms if idx == len(toks) - 1 else min(end_ms, cursor + max(60, round(span_ms * w / total_w)))
            words.append(WordStamp(w=tok, start_ms=cursor, end_ms=max(cursor + 60, w_end)))
            cursor = w_end

    async def analyze(
        self,
        path: Path,
        *,
        lyrics_lines: list[str] | None = None,
        line_starts_ms: list[int] | None = None,
        language: str | None = None,
        watch_words: list[str] | None = None,
    ) -> VocalResult:
        """Full vocal analysis: Demucs -> faster-whisper -> lyrics alignment -> censor-cut check."""
        if self.s.model == "fake":
            return await self._fake_analyze(
                path, lyrics_lines=lyrics_lines, line_starts_ms=line_starts_ms,
                language=language, watch_words=watch_words,
            )
        stereo = await decode_stereo(path)
        async with self.lock:
            now = time.monotonic()
            do_util_check = not self.is_loaded or (now - self._last_util_check >= UTIL_CHECK_INTERVAL_S)
            if do_util_check and self._last_used > 0:
                # Periodic short settle pause so nvidia-smi measures host/game GPU compute cleanly without our own tail.
                since_last = now - self._last_used
                if since_last < 1.0:
                    await asyncio.sleep(1.0 - since_last)
            try:
                own_mb = own_gpu_mb() + self._ct2_vram_mb if self.is_loaded else own_gpu_mb()
                await asyncio.to_thread(
                    ensure_gpu_idle,
                    self.s,
                    own_vram_mb=own_mb,
                    check_min_free=not self.is_loaded,
                    check_util=do_util_check,
                )
                if do_util_check:
                    self._last_util_check = time.monotonic()
            except GpuBusy:
                if self.is_loaded:
                    log.info("vocal: yielding GPU to another application, unloading models")
                    await asyncio.to_thread(self.close)
                raise
            self._last_used = time.monotonic()

            def run_gpu() -> tuple[float, np.ndarray, list[WordStamp], str | None]:
                demucs, asr, device = self._ensure_loaded()
                vocal_44k = self._separate_vocals_sync(stereo, demucs, device)
                mix_mono = stereo.mean(axis=0)
                ratio = _compute_vocal_ratio(mix_mono, vocal_44k)
                vocal_16k = _resample_linear(vocal_44k, DEMUCS_SR, WHISPER_SR)
                if ratio < VOCAL_RATIO_INSTRUMENTAL:
                    return ratio, vocal_16k, [], None
                words, lang = self._transcribe_sync(vocal_16k, asr, language)
                # Calibrate CTranslate2's cached allocator footprint once after its first real run.
                if device == "cuda" and not self._ct2_calibrated and self._baseline_other_mb is not None:
                    st_now = gpu_status()
                    if st_now is not None:
                        est_ct2 = st_now.used_mb - self._baseline_other_mb - own_gpu_mb()
                        self._ct2_vram_mb = max(self._ct2_vram_mb, min(4500, max(0, est_ct2)))
                        self._ct2_calibrated = True
                return ratio, vocal_16k, words, lang

            ratio, vocal_16k, words, lang = await asyncio.to_thread(run_gpu)
            self._last_used = time.monotonic()

        alignment = await asyncio.to_thread(
            align_lyrics,
            lyrics_lines or [],
            words,
            existing_line_starts_ms=line_starts_ms,
            vocal_mono=vocal_16k,
            sr=WHISPER_SR,
            watch_words=set(watch_words or []),
        )
        return VocalResult(vocal_ratio=ratio, language=lang, words=words, alignment=alignment)

    async def _fake_analyze(
        self,
        path: Path,
        *,
        lyrics_lines: list[str] | None,
        line_starts_ms: list[int] | None,
        language: str | None,
        watch_words: list[str] | None,
    ) -> VocalResult:
        """Deterministic lightweight vocal analysis for unit tests (`EMBEDDER_MODEL=fake`)."""
        stereo = await decode_stereo(path, sr=WHISPER_SR, max_s=10.0)
        mono = stereo.mean(axis=0)
        rms = float(np.sqrt(np.mean(mono.astype(np.float64) ** 2)))
        ratio = round(min(1.0, rms * 2.0), 4)
        words: list[WordStamp] = []
        t_ms = 500
        for line in lyrics_lines or ["hello world", "singing test"]:
            for tok in _tokenize_line(line):
                words.append(WordStamp(w=tok, start_ms=t_ms, end_ms=t_ms + 250))
                t_ms += 300
        alignment = align_lyrics(
            lyrics_lines or [],
            words,
            existing_line_starts_ms=line_starts_ms,
            vocal_mono=mono,
            sr=WHISPER_SR,
            watch_words=set(watch_words or []),
        )
        return VocalResult(vocal_ratio=ratio, language=language or "en", words=words, alignment=alignment)
