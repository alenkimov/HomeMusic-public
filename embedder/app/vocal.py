"""GPU vocal intelligence inside `embedder`:
1. Vocal stem separation via `BS-RoFormer` (`roformer-model-bs-roformer-vocals-revive-v3e-by-unwa`, batched fp16).
2. Word-level speech recognition via `faster-whisper` (`CTranslate2` `large-v3-turbo`, `BatchedInferencePipeline` + VAD).
3. Phoneme-level forced alignment via Meta `MMS_FA` (`torchaudio.pipelines.MMS_FA`, 1100+ languages, ±20–50 ms karaoke).
4. Audio censorship detection on the isolated vocal stem (muted/silenced words and ~1 kHz bleep tones).

Respects the same GPU VRAM guard (`pick_device` / `nvidia-smi`) and unloads models on idle. When `EMBEDDER_MODEL=fake`,
runs a fast deterministic fake pipeline so unit tests require no model downloads or GPU.
"""

from __future__ import annotations

import asyncio
import base64
import difflib
import gc
import importlib
import json
import logging
import re
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from .audio import AudioError, _run
from .config import Settings
from .models import GpuBusy, _drop_page_cache, ensure_gpu_idle, gpu_status, own_gpu_mb, pick_device
from .vocal_models import (
    ROFORMER_MODEL,
    ROFORMER_SR,
    force_align_mms,
    load_mms_fa,
    load_roformer,
    separate_vocals_roformer,
)

log = logging.getLogger("embedder.vocal")

DEMUCS_SR = ROFORMER_SR
WHISPER_SR = 16000
WHISPER_BATCH_CUDA = 16
MAX_VOCAL_SECONDS = 600.0  # cap at 10 minutes per track
WHISPER_MODEL = "turbo"  # faster-whisper large-v3-turbo (CTranslate2)
VOCAL_RATIO_INSTRUMENTAL = 0.04
UTIL_CHECK_INTERVAL_S = 15.0

_WORD_RE = re.compile(r"[\w']+", re.UNICODE)
_CJK_RE = re.compile(r"[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uac00-\ud7af]")
_HALLUCINATION_RE = re.compile(
    r"(?:субтитр\w*\s+(?:с?делал|создавал|подготовил|добавил)\w*|редактор\s+субтитр\w*|dimatorzok"
    r"|продолжение\s+следует|подписывайтесь\s+на\s+(?:мой\s+)?канал|спасибо\s+за\s+просмотр"
    r"|thanks?\s+for\s+watching|please\s+subscribe|like\s+and\s+subscribe"
    r"|ご\s*視\s*聴\s*あ\s*り\s*が\s*と\s*う|mbc\s*뉴스)",
    re.I,
)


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
    offset_iqr_ms: int | None = None
    forced_aligned: bool = False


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


def _display_tokens(line: str) -> list[tuple[str, str]]:
    """Return `(display_slice, raw_word)` per word so concatenating `display_slice` reproduces `line` verbatim."""
    matches = list(_WORD_RE.finditer(line))
    return [
        (line[0 if i == 0 else m.start() : len(line) if i == len(matches) - 1 else matches[i + 1].start()], m.group(0))
        for i, m in enumerate(matches)
    ]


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
            raw_text = str(entry.get("text") or entry.get("w") or "")
            m_word = _WORD_RE.search(raw_text)
            w = m_word.group(0) if m_word else raw_text.strip()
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


def _ngrams(text: str, n: int) -> set[str]:
    if len(text) < n:
        return {text} if text else set()
    return {text[i : i + n] for i in range(len(text) - n + 1)}


def whisper_match_ratio(lyrics_lines: list[str], whisper_words: list[WordStamp]) -> float:
    """Short-side n-gram containment between known `lyrics_lines` and Whisper words (CJK-aware & typo-tolerant)."""
    if not lyrics_lines or not whisper_words:
        return 0.0
    l_raw = " ".join(lyrics_lines).casefold().replace("ё", "е")
    w_raw = " ".join(w.w for w in whisper_words).casefold().replace("ё", "е")
    l_letters = [c for c in l_raw if c.isalpha()]
    w_letters = [c for c in w_raw if c.isalpha()]
    l_cjk = (len(_CJK_RE.findall(l_raw)) / len(l_letters)) if l_letters else 0.0
    w_cjk = (len(_CJK_RE.findall(w_raw)) / len(w_letters)) if w_letters else 0.0
    if l_cjk >= 0.25 and w_cjk >= 0.25:
        g_l = _ngrams("".join(re.findall(r"\w+", l_raw)), 2)
        g_w = _ngrams("".join(re.findall(r"\w+", w_raw)), 2)
    else:
        g_l = _ngrams(" ".join(_WORD_RE.findall(l_raw)), 4)
        g_w = _ngrams(" ".join(_WORD_RE.findall(w_raw)), 4)
    denom = min(len(g_l), len(g_w))
    if denom == 0:
        return 0.0
    return round(len(g_l & g_w) / denom, 4)


def align_lyrics(
    lyrics_lines: list[str],
    whisper_words: list[WordStamp],
    *,
    existing_line_starts_ms: list[int] | None = None,
    vocal_mono: np.ndarray | None = None,
    sr: int = WHISPER_SR,
    watch_words: set[str] | None = None,
    forced_spans: list[tuple[int, int]] | None = None,
) -> AlignmentOut:
    """Align known `lyrics_lines` onto `whisper_words` (upgrading timestamps with phoneme-level `forced_spans` from
    `MMS_FA` when available), returning match ratio, median timing offset, word-level lines, and censor-cut hits."""
    if not lyrics_lines or not whisper_words:
        return AlignmentOut(match_ratio=0.0 if lyrics_lines else None, suggested_offset_ms=None,
                            aligned_lines=[], censor_hits=[])

    # Flatten lyric tokens with (line_index, word_index_in_line, display_slice, norm_word).
    lyric_tokens: list[tuple[int, int, str, str]] = []
    for li, raw_line in enumerate(lyrics_lines):
        for wi, (disp, tok) in enumerate(_display_tokens(raw_line)):
            lyric_tokens.append((li, wi, disp, _norm_word(tok)))

    if not lyric_tokens:
        return AlignmentOut(match_ratio=None, suggested_offset_ms=None, aligned_lines=[], censor_hits=[])

    w_norms = [_norm_word(w.w) for w in whisper_words]
    l_norms = [t[3] for t in lyric_tokens]

    matcher = difflib.SequenceMatcher(a=l_norms, b=w_norms, autojunk=False)
    matched: dict[int, WordStamp] = {}
    for block in matcher.get_matching_blocks():
        for k in range(block.size):
            matched[block.a + k] = whisper_words[block.b + k]

    match_ratio = max(round(len(matched) / len(lyric_tokens), 4), whisper_match_ratio(lyrics_lines, whisper_words))

    use_forced = forced_spans is not None and len(forced_spans) == len(lyric_tokens) and match_ratio >= 0.35
    anchors = sorted(matched)
    stamped: list[tuple[int, int]] = []
    if use_forced and forced_spans is not None:
        stamped = forced_spans
    elif anchors:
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
    if stamped:
        by_line: dict[int, list[dict[str, object]]] = {}
        line_first_ms: dict[int, int] = {}
        line_anchored: set[int] = set()
        for idx, (li, _wi, tok, _norm) in enumerate(lyric_tokens):
            start_ms, end_ms = stamped[idx]
            by_line.setdefault(li, []).append({"t": start_ms, "end": max(start_ms + 80, end_ms), "text": tok})
            line_first_ms.setdefault(li, start_ms)
            if use_forced or idx in matched:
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
    offset_iqr_ms: int | None = None
    if len(offsets) >= 4:
        arr = np.array(offsets, dtype=np.float64)
        med = round(float(np.median(arr)))
        q25, q75 = np.percentile(arr, [25, 75])
        offset_iqr_ms = round(float(q75 - q25))
        if abs(med) <= 60_000:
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
        offset_iqr_ms=offset_iqr_ms,
        forced_aligned=bool(use_forced and aligned_lines and match_ratio >= 0.35),
    )


class VocalEngine:
    """Lazy-loaded GPU BS-RoFormer + faster-whisper + MMS_FA engine with idle VRAM unloading."""

    def __init__(self, settings: Settings) -> None:
        self.s = settings
        self.lock = asyncio.Lock()
        self._roformer = None
        self._roformer_chunk = 352800
        self._mms_bundle = None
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
        return self._roformer is not None or self._whisper is not None or self._mms_bundle is not None

    def close(self) -> None:
        if (
            self._roformer is not None
            or self._whisper is not None
            or self._whisper_model is not None
            or self._mms_bundle is not None
        ):
            self._roformer = None
            self._mms_bundle = None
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

    def _ensure_loaded(self):
        if (
            self._roformer is not None
            and self._whisper is not None
            and self._mms_bundle is not None
            and self._device is not None
        ):
            return self._roformer, self._roformer_chunk, self._whisper, self._mms_bundle, self._device
        fw = importlib.import_module("faster_whisper")

        device = pick_device(self.s)
        compute_type = "float16" if device == "cuda" else "int8"
        st_before_all = gpu_status() if device == "cuda" else None
        if st_before_all is not None:
            self._baseline_other_mb = max(0, st_before_all.used_mb - own_gpu_mb())
        log.info(
            "loading BS-RoFormer (%s) + faster-whisper (%s, %s) + MMS_FA on %s",
            ROFORMER_MODEL, WHISPER_MODEL, compute_type, device,
        )
        roformer, chunk_size = load_roformer(self.s.models_dir, device)
        mms_bundle = load_mms_fa(self.s.models_dir, device)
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
        for base in (self.s.models_dir / "hf", self.s.models_dir / "torch", self.s.models_dir / "roformer"):
            if base.is_dir():
                for p in base.rglob("*"):
                    if p.is_file() and p.suffix in (".safetensors", ".bin", ".pt", ".ckpt"):
                        _drop_page_cache(str(p))
        self._roformer = roformer
        self._roformer_chunk = chunk_size
        self._mms_bundle = mms_bundle
        self._whisper_model = whisper_model
        self._whisper = asr
        self._device = device
        return roformer, chunk_size, asr, mms_bundle, device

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
            seg_text = str(getattr(seg, "text", "") or "")
            if _HALLUCINATION_RE.search(seg_text):
                continue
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

            def run_gpu() -> tuple[float, np.ndarray, list[WordStamp], str | None, list[tuple[int, int]] | None]:
                roformer, chunk_size, asr, mms_bundle, device = self._ensure_loaded()
                vocal_44k = separate_vocals_roformer(stereo, roformer, chunk_size, device)
                mix_mono = stereo.mean(axis=0)
                ratio = _compute_vocal_ratio(mix_mono, vocal_44k)
                vocal_16k = _resample_linear(vocal_44k, DEMUCS_SR, WHISPER_SR)
                if ratio < VOCAL_RATIO_INSTRUMENTAL:
                    return ratio, vocal_16k, [], None, None
                words, lang = self._transcribe_sync(vocal_16k, asr, language)
                forced_spans: list[tuple[int, int]] | None = None
                if lyrics_lines and whisper_match_ratio(lyrics_lines, words) >= 0.35:
                    forced_spans = force_align_mms(vocal_16k, lyrics_lines, mms_bundle, device)
                # Calibrate CTranslate2's cached allocator footprint once after its first real run.
                if device == "cuda" and not self._ct2_calibrated and self._baseline_other_mb is not None:
                    st_now = gpu_status()
                    if st_now is not None:
                        est_ct2 = st_now.used_mb - self._baseline_other_mb - own_gpu_mb()
                        self._ct2_vram_mb = max(self._ct2_vram_mb, min(4500, max(0, est_ct2)))
                        self._ct2_calibrated = True
                return ratio, vocal_16k, words, lang, forced_spans

            ratio, vocal_16k, words, lang, forced_spans = await asyncio.to_thread(run_gpu)
            self._last_used = time.monotonic()

        alignment = await asyncio.to_thread(
            align_lyrics,
            lyrics_lines or [],
            words,
            existing_line_starts_ms=line_starts_ms,
            vocal_mono=vocal_16k,
            sr=WHISPER_SR,
            watch_words=set(watch_words or []),
            forced_spans=forced_spans,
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


async def analyze_bytes(
    engine: VocalEngine,
    raw: bytes,
    meta_b64: str,
) -> VocalResult:
    """Analyze uploaded temporary audio bytes (for candidate verification) inside an auto-cleaned TemporaryDirectory."""
    if not raw or len(raw) > 150 * 1024 * 1024:
        raise AudioError("invalid audio payload size")
    meta: dict[str, object] = {}
    if meta_b64:
        try:
            parsed = json.loads(base64.b64decode(meta_b64.encode("ascii")).decode("utf-8"))
            if isinstance(parsed, dict):
                meta = parsed
        except (ValueError, UnicodeDecodeError) as exc:
            raise AudioError("invalid vocal metadata header") from exc
    suffix = str(meta.get("suffix") or ".audio")
    if not re.fullmatch(r"\.[a-z0-9]{1,8}", suffix.lower()):
        suffix = ".audio"
    raw_lyrics = meta.get("lyrics_lines")
    lyrics_lines = [str(x) for x in raw_lyrics] if isinstance(raw_lyrics, list) else []
    raw_starts = meta.get("line_starts_ms")
    line_starts = [int(x) for x in raw_starts] if isinstance(raw_starts, list) else None
    language = str(meta.get("language")) if meta.get("language") else None
    raw_watch = meta.get("watch_words")
    watch_words = [str(x) for x in raw_watch] if isinstance(raw_watch, list) else []
    with tempfile.TemporaryDirectory(prefix="vocal-cand-") as tmp:
        audio_path = Path(tmp) / f"candidate{suffix}"
        await asyncio.to_thread(audio_path.write_bytes, raw)
        return await engine.analyze(
            audio_path,
            lyrics_lines=lyrics_lines,
            line_starts_ms=line_starts,
            language=language,
            watch_words=watch_words,
        )
