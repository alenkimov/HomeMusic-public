"""ffprobe/ffmpeg wrappers: file info, silence detection and post-download checks."""

from __future__ import annotations

import asyncio
import json
import logging
import math
import os
import re
import shutil
from pathlib import Path

from pydantic import BaseModel

from app.net import in_background

log = logging.getLogger(__name__)

_SILENCE_START = re.compile(r"silence_start:\s*(-?[\d.]+)")
_SILENCE_END = re.compile(r"silence_end:\s*(-?[\d.]+)")
_DURATION = re.compile(r"Duration:\s*(\d+):(\d{2}):(\d{2}(?:\.\d+)?)")


class ProbeError(Exception):
    """The file can't be opened/decoded by ffprobe (or ffprobe itself is unavailable)."""


class ProbeInfo(BaseModel):
    duration_s: float
    bitrate_kbps: int | None = None
    codec: str | None = None
    sample_rate: int | None = None
    channels: int | None = None
    format_name: str | None = None
    # format + audio stream tags, keys lower-cased (Vorbis comments live on the stream in ogg/opus)
    tags: dict[str, str] = {}


class PostcheckResult(BaseModel):
    ok: bool
    reason: str | None = None
    warnings: list[str] = []
    info: ProbeInfo | None = None
    silences: list[tuple[float, float]] = []
    # what the file sounds like when that is less than it says (`sounds_like`): 128 or 192 kbps; None — as it says,
    # or not told
    blown_from_kbps: int | None = None


def ffprobe_bin() -> str:
    return os.environ.get("FFPROBE_BIN") or "ffprobe"


def ffmpeg_bin() -> str:
    return os.environ.get("FFMPEG_BIN") or "ffmpeg"


_BG_PROC_LIMIT = 2
_bg_proc_gate: asyncio.Semaphore | None = None


def _bg_gate() -> asyncio.Semaphore:
    global _bg_proc_gate
    if _bg_proc_gate is None:
        _bg_proc_gate = asyncio.Semaphore(_BG_PROC_LIMIT)
    return _bg_proc_gate


def yielding(*args: str) -> list[str]:
    """The command as background work runs it (a transfer's downloads, `app.net.in_background`): below everything
    else in the CPU and the disk (`nice`, `ionice`), with single-threaded ffmpeg decode/filters so background work
    never causes an all-core CPU spike. Work the user waits for runs as it is."""
    if not in_background():
        return list(args)
    out = list(args)
    if out and os.path.basename(out[0]).startswith("ffmpeg") and "-threads" not in out:
        out = [out[0], "-threads", "1", "-filter_threads", "1", *out[1:]]
    if ionice := shutil.which("ionice"):
        out = [ionice, "-c2", "-n7", *out]
    if nice := shutil.which("nice"):
        out = [nice, "-n", "15", *out]
    return out


async def _run(*args: str, timeout: float) -> tuple[int, bytes, bytes]:
    if in_background():
        async with _bg_gate():
            return await _exec(*args, limit_s=timeout)
    return await _exec(*args, limit_s=timeout)


async def _exec(*args: str, limit_s: float) -> tuple[int, bytes, bytes]:
    try:
        proc = await asyncio.create_subprocess_exec(
            *yielding(*args),
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
    except FileNotFoundError as e:
        raise ProbeError(f"{args[0]} not found") from e
    try:
        out, err = await asyncio.wait_for(proc.communicate(), limit_s)
    except (TimeoutError, asyncio.CancelledError):
        proc.kill()
        await proc.wait()
        raise
    return proc.returncode or 0, out, err


async def remux_webm(src: Path, dest: Path) -> None:
    code, _, err = await _run(ffmpeg_bin(), "-nostdin", "-loglevel", "error", "-i", str(src),
                              "-map", "0:a:0", "-c:a", "copy", str(dest), timeout=60)
    if code:
        raise ProbeError(err.decode("utf-8", "replace").strip() or "Не удалось подготовить файл")


async def write_audio_excerpt(src: Path, dest: Path, start: float, end: float) -> None:
    """Decode only the selected interval. WAV carries no encoder padding around the cut."""
    code, _, err = await _run(
        ffmpeg_bin(), "-nostdin", "-v", "error", "-ss", str(start), "-i", str(src),
        "-t", str(end - start), "-map", "0:a:0", "-ac", "2", "-ar", "44100", "-c:a", "pcm_s16le",
        str(dest), timeout=60,
    )
    if code:
        raise ProbeError(err.decode("utf-8", "replace").strip() or "Не удалось вырезать отрывок")


def _int(v: object) -> int | None:
    try:
        return int(float(v))  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None


def _float(v: object) -> float | None:
    try:
        f = float(v)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) and f >= 0 else None  # drop NaN/inf/negatives


def parse_ffprobe_json(data: dict) -> ProbeInfo:
    """Build ProbeInfo from `ffprobe -show_format -show_streams -print_format json` output."""
    streams = data.get("streams") or []
    audio = next((s for s in streams if s.get("codec_type") == "audio"), None)
    if audio is None:
        raise ProbeError("no audio stream")
    fmt = data.get("format") or {}
    duration = _float(audio.get("duration")) or _float(fmt.get("duration"))
    if duration is None:
        raise ProbeError("unknown duration")
    bit_rate = _int(audio.get("bit_rate")) or _int(fmt.get("bit_rate"))
    tags: dict[str, str] = {}
    for src in (fmt.get("tags") or {}, audio.get("tags") or {}):
        for k, v in src.items():
            tags.setdefault(str(k).lower(), str(v))
    return ProbeInfo(
        duration_s=duration,
        bitrate_kbps=round(bit_rate / 1000) if bit_rate else None,
        codec=audio.get("codec_name"),
        sample_rate=_int(audio.get("sample_rate")),
        channels=_int(audio.get("channels")),
        format_name=fmt.get("format_name"),
        tags=tags,
    )


async def probe(path: Path | str, timeout: float = 60) -> ProbeInfo:
    """Run ffprobe on the file. Raises ProbeError if it can't be opened or has no audio stream."""
    path = Path(path)
    if not path.is_file():
        raise ProbeError(f"file not found: {path}")
    code, out, err = await _run(
        ffprobe_bin(), "-v", "error", "-print_format", "json", "-show_format", "-show_streams", str(path),
        timeout=timeout,
    )
    if code != 0:
        raise ProbeError(err.decode("utf-8", "replace").strip() or f"ffprobe exited with {code}")
    try:
        data = json.loads(out.decode("utf-8", "replace"))
    except json.JSONDecodeError as e:
        raise ProbeError(f"bad ffprobe output: {e}") from e
    return parse_ffprobe_json(data)


def parse_silencedetect(stderr: str) -> list[tuple[float, float]]:
    """Parse ffmpeg `silencedetect` log lines. An unterminated silence is closed at the input duration."""
    silences: list[tuple[float, float]] = []
    start: float | None = None
    for line in stderr.splitlines():
        if m := _SILENCE_START.search(line):
            start = max(0.0, float(m.group(1)))
        elif (m := _SILENCE_END.search(line)) and start is not None:
            silences.append((start, float(m.group(1))))
            start = None
    if start is not None and (m := _DURATION.search(stderr)):
        h, mnt, s = m.groups()
        end = int(h) * 3600 + int(mnt) * 60 + float(s)
        if end > start:
            silences.append((start, end))
    return silences


async def detect_silences(
    path: Path | str, min_s: float = 0.7, noise_db: float = -50, timeout: float = 300
) -> list[tuple[float, float]]:
    """(start_s, end_s) of every silence at least `min_s` long and quieter than `noise_db`."""
    code, _, err = await _run(
        ffmpeg_bin(), "-hide_banner", "-nostats", "-nostdin", "-i", str(path),
        "-vn", "-af", f"silencedetect=noise={noise_db}dB:d={min_s}", "-f", "null", "-",
        timeout=timeout,
    )
    text = err.decode("utf-8", "replace")
    if code != 0:
        raise ProbeError(text.strip().splitlines()[-1] if text.strip() else f"ffmpeg exited with {code}")
    return parse_silencedetect(text)


SPECTRUM_S = 45  # of the middle of the track are listened to
SPECTRUM_MIN_S = 20  # a shorter file tells nothing
# how much quieter than the whole the sound above 16.5 and above 19 kHz is when the encoder cut it there (dB). In a
# library of real files: an MP3 of 128 has −87 above 16.5 kHz and AAC of 128 −70…−77, where an honest 160…320 has
# −30…−53; an MP3 of 160…192 has −85…−105 above 19 kHz, where a 320 has −35…−62.
CUT_16K_DB = -65.0
CUT_19K_DB = -75.0
BLOWN_STEP = 64  # a file says this much more than it sounds like: it was made of a poorer one

_RMS_RE = re.compile(r"Parsed_astats_(\d+).*RMS level dB:\s*(-?[\d.]+|-inf)")


async def sounds_like(path: Path | str, info: ProbeInfo, timeout: float = 90) -> int | None:
    """The bitrate the file's sound is worth, by where its spectrum ends: 128 (nothing above ~16 kHz), 192 (nothing
    above ~19 kHz) or None — the whole band is there, or it cannot be told (a short file, a low sample rate, a
    failure). Lossy encoders cut the top of the band, the more the lower the bitrate, and no re-encoding brings it
    back: a "320" or a FLAC with nothing above 16 kHz was made of a 128. An estimate, not a proof — a quiet old
    recording may have no top either."""
    if info.duration_s < SPECTRUM_MIN_S or (info.sample_rate or 0) < 40000:
        return None
    start = max(0.0, info.duration_s / 2 - SPECTRUM_S / 2)
    stats = "astats=measure_perchannel=none:measure_overall=RMS_level"
    graph = ("[0:a]aformat=channel_layouts=mono,asplit=3[a][b][c];"
             f"[a]{stats}[oa];"
             f"[b]firequalizer=gain_entry='entry(16300,-140);entry(16700,0)',{stats}[ob];"
             f"[c]firequalizer=gain_entry='entry(18800,-140);entry(19200,0)',{stats}[oc]")
    try:
        code, _, err = await _run(
            ffmpeg_bin(), "-hide_banner", "-nostats", "-nostdin", "-ss", f"{start:.1f}", "-t", str(SPECTRUM_S),
            "-i", str(path), "-vn", "-filter_complex", graph,
            "-map", "[oa]", "-f", "null", "-", "-map", "[ob]", "-f", "null", "-", "-map", "[oc]", "-f", "null", "-",
            timeout=timeout)
    except (ProbeError, TimeoutError) as e:
        log.warning("spectrum of %s not measured: %s", path, e)
        return None
    found = sorted((int(n), v) for n, v in _RMS_RE.findall(err.decode("utf-8", "replace")))
    if code != 0 or len(found) != 3 or found[0][1] == "-inf":
        return None
    whole, above16, above19 = (float("-inf") if v == "-inf" else float(v) for _, v in found)
    if above16 - whole < CUT_16K_DB:
        return 128
    if above19 - whole < CUT_19K_DB:
        return 192
    return None


def middle_silences(
    silences: list[tuple[float, float]], duration: float, edge_s: float = 5
) -> list[tuple[float, float]]:
    """Silences fully inside the track body, ignoring ones touching the first/last `edge_s` seconds."""
    return [(s, e) for s, e in silences if s >= edge_s and e <= duration - edge_s]


def fmt_ts(seconds: float) -> str:
    """`94.3` -> `"1:34"`, `3725` -> `"1:02:05"`."""
    total = max(0, int(seconds))
    h, rest = divmod(total, 3600)
    m, s = divmod(rest, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def _fmt_secs(x: float) -> str:
    return f"{x:.1f}"


async def postcheck(
    path: Path | str,
    expected_duration_s: int | None,
    tolerance_s: int = 3,
    silence_warn_s: float = 0.7,
) -> PostcheckResult:
    """Post-download checks: the file opens, duration matches, no suspicious mid-track silences.

    Duration mismatch -> ok=False. Silences only add (Russian, user-facing) warnings.
    """
    try:
        info = await probe(path)
    except ProbeError as e:
        return PostcheckResult(ok=False, reason=f"Файл не открывается: {e}")
    if info.duration_s <= 0:
        return PostcheckResult(ok=False, reason="Файл пустой (длительность 0)", info=info)
    if expected_duration_s and abs(info.duration_s - expected_duration_s) > tolerance_s:
        return PostcheckResult(
            ok=False,
            reason=(
                f"Длительность {fmt_ts(info.duration_s)} не совпадает с ожидаемой "
                f"{fmt_ts(expected_duration_s)} (допуск ±{tolerance_s} с)"
            ),
            info=info,
        )
    warnings: list[str] = []
    found: list[tuple[float, float]] = []
    try:
        found = middle_silences(await detect_silences(path, min_s=silence_warn_s), info.duration_s)
    except (ProbeError, TimeoutError) as e:
        log.warning("silencedetect failed for %s: %s", path, e)
    for start, end in found:
        warnings.append(f"Возможно, запикано: тишина {_fmt_secs(end - start)} с на {fmt_ts(start)}")
    like = await sounds_like(path, info)
    blown = like if like and (info.bitrate_kbps or 0) >= like + BLOWN_STEP else None
    return PostcheckResult(ok=True, warnings=warnings, info=info, silences=found, blown_from_kbps=blown)
