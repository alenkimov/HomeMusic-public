"""ffprobe/ffmpeg wrappers: file info, silence detection and post-download checks."""

from __future__ import annotations

import asyncio
import json
import logging
import math
import os
import re
import shutil
from dataclasses import dataclass
from pathlib import Path

from pydantic import BaseModel

from app.net import in_background

log = logging.getLogger(__name__)

_SILENCE_START = re.compile(r"silence_start:\s*(-?[\d.]+)")
_SILENCE_END = re.compile(r"silence_end:\s*(-?[\d.]+)")
_DURATION = re.compile(r"Duration:\s*(\d+):(\d{2}):(\d{2}(?:\.\d+)?)")
_INTEGRATED_RE = re.compile(r"Summary:\s*.*?^\s*I:\s*(-?[\d.]+)\s*LUFS", re.MULTILINE | re.DOTALL)
_PEAK_RE = re.compile(r"^\s*Peak:\s*(-?[\d.]+)\s*dBFS", re.MULTILINE)
_PARSED_SD_RE = re.compile(r"^\[Parsed_silencedetect_(\d+)\b")
_SD_TAG_RE = re.compile(r"^\[((?:Parsed_silencedetect_\d+|silencedetect)[^\]]*)\]")
_LAVFI_START_RE = re.compile(r"^lavfi\.silence_start=(-?[\d.]+)\s*$")
_LAVFI_END_RE = re.compile(r"^lavfi\.silence_end=(-?[\d.]+)\s*$")

SILENCE_NOISE_DB = -60
SILENCE_MIN_S = 0.25
# Safety cap: never trim more than 35% of a track's duration as leading/trailing silence (ambient intros/outros).
MAX_TRIM_SHARE = 0.35


@dataclass(frozen=True, slots=True)
class LoudnessInfo:
    loudness_lufs: float | None = None
    sample_peak: float | None = None
    music_start_ms: int | None = None
    music_end_ms: int | None = None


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


def _parse_duration_s(stderr: str) -> float | None:
    m = _DURATION.search(stderr)
    if not m:
        return None
    h, mn, sec = int(m.group(1)), int(m.group(2)), float(m.group(3))
    val = h * 3600 + mn * 60 + sec
    return val if math.isfinite(val) and val > 0 else None


def parse_loudness_stderr(stderr: str, duration_s: float | None = None) -> LoudnessInfo:
    """Parse ffmpeg `ebur128=peak=sample,silencedetect` stderr into normalized metrics."""
    lufs: float | None = None
    if m := _INTEGRATED_RE.search(stderr):
        v = float(m.group(1))
        if math.isfinite(v) and -70.0 < v <= 6.0:
            lufs = round(v, 2)

    peak: float | None = None
    peak_matches = _PEAK_RE.findall(stderr)
    if peak_matches:
        v_db = float(peak_matches[-1])
        if math.isfinite(v_db) and -90.0 <= v_db <= 12.0:
            peak = round(max(0.0001, min(10.0, 10.0 ** (v_db / 20.0))), 4)

    dur = duration_s if duration_s and duration_s > 0 else _parse_duration_s(stderr)

    intervals: list[tuple[float, float | None]] = []
    cur_start: float | None = None
    for line in stderr.splitlines():
        if ms := _SILENCE_START.search(line):
            cur_start = max(0.0, float(ms.group(1)))
        elif me := _SILENCE_END.search(line):
            end_s = max(0.0, float(me.group(1)))
            start_s = cur_start if cur_start is not None else 0.0
            intervals.append((start_s, end_s))
            cur_start = None
    if cur_start is not None:
        intervals.append((cur_start, None))

    music_start_ms: int | None = None
    music_end_ms: int | None = None
    if dur and dur > 1.0:
        max_trim_s = dur * MAX_TRIM_SHARE
        start_s = 0.0
        if intervals:
            first_start, first_end = intervals[0]
            if first_start <= 0.08 and first_end is not None and 0.0 < first_end <= max_trim_s:
                start_s = first_end
        end_s = dur
        if intervals:
            last_start, last_end = intervals[-1]
            reaches_end = last_end is None or last_end >= dur - 0.15
            if reaches_end and last_start > start_s + 1.0 and (dur - last_start) <= max_trim_s:
                end_s = last_start
        music_start_ms = round(start_s * 1000)
        music_end_ms = round(end_s * 1000)

    return LoudnessInfo(
        loudness_lufs=lufs,
        sample_peak=peak,
        music_start_ms=music_start_ms,
        music_end_ms=music_end_ms,
    )


def split_combined_silences(stderr: str) -> tuple[str, str]:
    """Split stderr from `[0:a]asplit=2[sd][ld];[sd]silencedetect...[osd];[ld]ebur128,silencedetect...[old]`."""
    raw_lines = stderr.splitlines()
    found_indices = {
        int(m.group(1))
        for line in raw_lines
        if (m := _PARSED_SD_RE.match(line)) is not None
    }
    warn_idx = min(found_indices) if len(found_indices) >= 2 else 1
    warn_lines: list[str] = []
    loud_lines: list[str] = []
    for line in raw_lines:
        if m := _PARSED_SD_RE.match(line):
            idx = int(m.group(1))
            if idx == warn_idx:
                warn_lines.append(line)
            else:
                loud_lines.append(line)
        else:
            if _DURATION.search(line):
                warn_lines.append(line)
            loud_lines.append(line)
    return "\n".join(warn_lines), "\n".join(loud_lines)


async def detect_silences(
    path: Path | str, min_s: float = 0.7, noise_db: float = -50, timeout: float = 300
) -> list[tuple[float, float]]:
    """(start_s, end_s) of every silence at least `min_s` long and quieter than `noise_db`."""
    code, _, err = await _run(
        ffmpeg_bin(), "-hide_banner", "-nostats", "-nostdin", "-i", str(path),
        "-vn", "-sn", "-dn", "-af", f"silencedetect=noise={noise_db}dB:d={min_s}", "-f", "null", "-",
        timeout=timeout,
    )
    text = err.decode("utf-8", "replace")
    if code != 0:
        raise ProbeError(text.strip().splitlines()[-1] if text.strip() else f"ffmpeg exited with {code}")
    return parse_silencedetect(text)


def _parse_ametadata_silences(stdout: str, duration_s: float | None = None) -> list[tuple[float, float]]:
    silences: list[tuple[float, float]] = []
    start: float | None = None
    for line in stdout.splitlines():
        if m := _LAVFI_START_RE.match(line):
            start = max(0.0, float(m.group(1)))
        elif (m := _LAVFI_END_RE.match(line)) and start is not None:
            silences.append((start, max(0.0, float(m.group(1)))))
            start = None
    if start is not None and duration_s and duration_s > start:
        silences.append((start, duration_s))
    return silences


def _silences_close(a: list[tuple[float, float]], b: list[tuple[float, float]]) -> bool:
    if len(a) != len(b):
        return False
    return all(abs(x0 - y0) <= 0.02 and abs(x1 - y1) <= 0.02 for (x0, x1), (y0, y1) in zip(a, b, strict=True))


def _extract_loudness_stderr_for_branch(
    stderr: str, warn_silences: list[tuple[float, float]], duration_s: float | None
) -> str:
    raw_lines = stderr.splitlines()
    by_tag: dict[str, list[str]] = {}
    non_sd: list[str] = []
    for line in raw_lines:
        if m := _SD_TAG_RE.match(line):
            by_tag.setdefault(m.group(1), []).append(line)
        else:
            non_sd.append(line)
    if not by_tag:
        return stderr
    if not warn_silences:
        sd_lines = [ln for lines in by_tag.values() for ln in lines]
        return "\n".join([*non_sd, *sd_lines])
    dur_hint = duration_s or _parse_duration_s(stderr)
    parsed_by_tag: dict[str, list[tuple[float, float]]] = {}
    for tag, lines in by_tag.items():
        text_block = "\n".join(lines)
        ivs = parse_silencedetect(text_block)
        if dur_hint and lines and _SILENCE_START.search(lines[-1]) and not _SILENCE_END.search(lines[-1]):
            ms = _SILENCE_START.search(lines[-1])
            if ms and dur_hint > float(ms.group(1)):
                ivs.append((max(0.0, float(ms.group(1))), dur_hint))
        parsed_by_tag[tag] = ivs
    if len(by_tag) == 1:
        only_tag = next(iter(by_tag))
        if _silences_close(parsed_by_tag[only_tag], warn_silences):
            return "\n".join(non_sd)
        return "\n".join([*non_sd, *by_tag[only_tag]])
    warn_tag = next((t for t, ivs in parsed_by_tag.items() if _silences_close(ivs, warn_silences)), None)
    loud_lines = [ln for t, lines in by_tag.items() if t != warn_tag for ln in lines]
    return "\n".join([*non_sd, *loud_lines])


async def analyze_silences_and_loudness(
    path: Path | str,
    *,
    min_s: float = 0.7,
    noise_db: float = -50,
    duration_s: float | None = None,
    limit_s: float = 300,
) -> tuple[list[tuple[float, float]], LoudnessInfo]:
    """Compute censor-gap `silencedetect` and EBU R128 + edge-trim `LoudnessInfo` in one ffmpeg decode pass."""
    flt = (
        "[0:a]asplit=2[sd][ld];"
        f"[sd]silencedetect=noise={noise_db}dB:d={min_s},ametadata=mode=print:file=-[osd];"
        f"[ld]ebur128=peak=sample:framelog=quiet,silencedetect=n={SILENCE_NOISE_DB}dB:d={SILENCE_MIN_S}[old]"
    )
    code, out, err = await _run(
        ffmpeg_bin(), "-hide_banner", "-nostats", "-nostdin", "-i", str(path),
        "-vn", "-sn", "-dn", "-filter_complex", flt,
        "-map", "[osd]", "-f", "null", os.devnull,
        "-map", "[old]", "-f", "null", os.devnull,
        timeout=limit_s,
    )
    err_text = err.decode("utf-8", "replace")
    if code != 0:
        raise ProbeError(err_text.strip().splitlines()[-1] if err_text.strip() else f"ffmpeg exited with {code}")
    dur = duration_s if duration_s and duration_s > 0 else _parse_duration_s(err_text)
    warn_silences = _parse_ametadata_silences(out.decode("utf-8", "replace"), duration_s=dur)
    loud_stderr = _extract_loudness_stderr_for_branch(err_text, warn_silences, dur)
    return warn_silences, parse_loudness_stderr(loud_stderr, duration_s=dur)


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
            "-i", str(path), "-vn", "-sn", "-dn", "-filter_complex", graph,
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


_DEFAULT_POSTCHECK = postcheck


async def postcheck_and_loudness(
    path: Path | str,
    *,
    expected_s: int | None = None,
    tolerance_s: int = 3,
    silence_warn_s: float = 0.7,
    min_kbps: int | None = None,
    check_blown: bool = True,
) -> tuple[PostcheckResult, LoudnessInfo]:
    """Post-download check combined with EBU R128 loudness and edge-trim analysis in one ffmpeg pass."""
    empty = LoudnessInfo()
    if postcheck is not _DEFAULT_POSTCHECK:
        res = await postcheck(path, expected_s, tolerance_s, silence_warn_s)
        if res.ok and min_kbps is not None and res.info and res.info.bitrate_kbps and res.info.bitrate_kbps < min_kbps:
            return PostcheckResult(
                ok=False,
                reason=f"Низкий битрейт ({res.info.bitrate_kbps} кбит/с < {min_kbps} кбит/с)",
                info=res.info,
            ), empty
        return res, empty
    try:
        info = await probe(path)
    except ProbeError as e:
        return PostcheckResult(ok=False, reason=f"Файл не открывается: {e}"), empty
    if info.duration_s <= 0:
        return PostcheckResult(ok=False, reason="Файл пустой (длительность 0)", info=info), empty
    if expected_s and abs(info.duration_s - expected_s) > tolerance_s:
        return PostcheckResult(
            ok=False,
            reason=(
                f"Длительность {fmt_ts(info.duration_s)} не совпадает с ожидаемой "
                f"{fmt_ts(expected_s)} (допуск ±{tolerance_s} с)"
            ),
            info=info,
        ), empty
    if min_kbps is not None and info.bitrate_kbps is not None and info.bitrate_kbps < min_kbps:
        return PostcheckResult(
            ok=False,
            reason=f"Низкий битрейт ({info.bitrate_kbps} кбит/с < {min_kbps} кбит/с)",
            info=info,
        ), empty
    warnings: list[str] = []
    found: list[tuple[float, float]] = []
    loud = empty
    try:
        raw_silences, loud = await analyze_silences_and_loudness(
            path, min_s=silence_warn_s, duration_s=info.duration_s
        )
        found = middle_silences(raw_silences, info.duration_s)
    except (ProbeError, TimeoutError) as e:
        log.warning("combined silencedetect/ebur128 failed for %s: %s", path, e)
    for start, end in found:
        warnings.append(f"Возможно, запикано: тишина {_fmt_secs(end - start)} с на {fmt_ts(start)}")
    blown: int | None = None
    if check_blown:
        like = await sounds_like(path, info)
        blown = like if like and (info.bitrate_kbps or 0) >= like + BLOWN_STEP else None
    return PostcheckResult(ok=True, warnings=warnings, info=info, silences=found, blown_from_kbps=blown), loud
