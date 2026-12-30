"""Copies of a picked file on the Hub's disk: a server copy streams read while it grows, and a local copy of a
source with no plain HTTP audio."""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import logging
import os
import shutil
import time
from collections.abc import AsyncIterator
from dataclasses import dataclass
from pathlib import Path
from tempfile import mkdtemp
from typing import Literal

import httpx

from app.config import get_settings
from app.errors import EXTERNAL_ERRORS
from app.library.probe import ProbeError, remux_webm
from app.listen.state import (
    FIRST_AUDIO_S,
    LOCAL_DIR,
    Choice,
    ListenError,
    Media,
    _choices,
    _copies,
    _Copy,
    _fetching,
    _Job,
    _spawn,
    _track_addresses,
    is_file_ref,
    open_stream,
    remember_files,
)
from app.net import Priority, in_background, priority_context
from app.providers.base import Candidate, StreamSource, file_ref
from app.services import svc

log = logging.getLogger(__name__)


_calm: asyncio.Event | None = None  # set while no copy of a played track downloads (`_stir`)


def _downloads_only(c: Choice) -> bool:
    provider = svc.providers.get(c.candidate.provider) if c.kind == "full" and c.candidate else None
    return provider is not None and not getattr(provider, "streams", True)


def _uses_local_copy(c: Choice) -> bool:
    return _downloads_only(c) or (is_file_ref(c.ref) and
                                  (c.ref in _fetching or (c.local is not None and c.local.is_file())))


@dataclass(frozen=True)
class PreparedAudio:
    path: Path
    suffix: str


def _read_kept_note(ref: str, candidate: Candidate | None = None) -> tuple[Path, str, int] | None:
    """Read a completed server copy's `COPY_NOTE` and verify its on-disk byte size."""
    path = get_settings().staging_dir / LOCAL_DIR / _local_name(ref) / COPY_NAME
    try:
        note = json.loads((path.parent / COPY_NOTE).read_text())
        size = path.stat().st_size
    except (OSError, ValueError):
        return None
    if not size or note.get("size") != size:
        return None
    if candidate is not None and (note.get("provider"), note.get("provider_id")) != (
        candidate.provider,
        candidate.provider_id,
    ):
        return None
    media_type = note.get("media_type") or ""
    if not isinstance(media_type, str) or media_type not in STREAM_SUFFIXES:
        return None
    return path, media_type, size


def _mem_prepared_file(ref: str, candidate: Candidate | None = None) -> PreparedAudio | None:
    c = _choices.get(ref)
    if (c is not None and (candidate is None or _same_file(c.candidate, candidate))
            and c.local is not None and c.local.is_file()):
        return PreparedAudio(c.local, c.local.suffix)
    cp = _copies.get(ref)
    if (cp is not None and (candidate is None or _same_file(cp.cand, candidate))
            and cp.done and cp.failed is None and cp.have and cp.path.is_file()):
        if suffix := STREAM_SUFFIXES.get(cp.media_type):
            return PreparedAudio(cp.path, suffix)
    return None


def prepared_file(ref: str, candidate: Candidate | None = None) -> PreparedAudio | None:
    """A whole server-side copy of this exact file. A partial stream isn't ready to be filed."""
    if hit := _mem_prepared_file(ref, candidate):
        return hit
    # a whole copy on the disk the other process made (the api's player, the worker's download): its note says which
    # file it is (`COPY_NOTE`)
    if (kept := _read_kept_note(ref, candidate)) is None:
        return None
    path, media_type, _ = kept
    return PreparedAudio(path, STREAM_SUFFIXES[media_type])


async def async_prepared_file(ref: str, candidate: Candidate | None = None) -> PreparedAudio | None:
    """Non-blocking version of `prepared_file` for async request/playback paths."""
    return await asyncio.to_thread(prepared_file, ref, candidate)


async def prepare_file(cand: Candidate) -> PreparedAudio:
    """Finish the copy already playing, or download the candidate once if nobody opened it yet."""
    ref = file_ref(cand.provider, cand.provider_id)
    if ready := await async_prepared_file(ref):
        await asyncio.to_thread(os.utime, ready.path)
        return ready
    await remember_files([cand])
    c = _choices.get(ref) or Choice(ref, "full", cand.artist, cand.title, cand.duration_s, candidate=cand, verified=True)
    cp = _copies.get(ref)
    if cp is not None and cp.failed is None and _same_file(cp.cand, cand):
        cp = _server_copy(c, background=False)
        await cp.until(cp.settled)
        if cp.failed is not None:
            raise cp.failed
        if ready := await async_prepared_file(ref):
            return ready
    path = await _predownload(c)
    if current := _choices.get(ref):
        current.local = path
    else:
        _choices[ref] = c
    return PreparedAudio(path, path.suffix)


async def stage_prepared_file(ref: str, folder: Path) -> Path:
    """Copy the completed download for tagging, leaving the player's copy untouched."""
    audio = await async_prepared_file(ref)
    if audio is None:
        raise ListenError(409, "Файл ещё не скачан или уже удалён из временного хранилища. Нажмите «Скачать».")
    return await _stage_audio(audio, folder)


async def stage_playback_file(candidate: Candidate, folder: Path, track_ref: str | None) -> Path | None:
    """Reuse the selected recording's completed or in-flight copy, keeping the playback file untouched."""
    exact = file_ref(candidate.provider, candidate.provider_id)
    refs = list(dict.fromkeys([exact, *(await _track_addresses(track_ref) if track_ref and track_ref != exact else [])]))
    for ref in refs:
        if audio := await async_prepared_file(ref, candidate):
            return await _stage_audio(audio, Path(mkdtemp(prefix="playback-", dir=folder)))
    for ref in refs:
        if (copy := _copies.get(ref)) is not None and not copy.settled() and _same_file(copy.cand, candidate):
            copy.whole()
            copy.prio.foreground()
            _stir()
            await copy.until(copy.settled)
            if audio := await async_prepared_file(ref, candidate):
                return await _stage_audio(audio, Path(mkdtemp(prefix="playback-", dir=folder)))
        if (job := _fetching.get(ref)) is not None and _same_file(job.candidate, candidate):
            job.prio.foreground()
            try:
                path = await asyncio.shield(job.task)
            except ListenError as e:
                log.debug("listen copies: foreground fetch failed for %s: %s", ref, e)
                continue
            return await _stage_audio(PreparedAudio(path, path.suffix), Path(mkdtemp(prefix="playback-", dir=folder)))
    return None


async def _stage_audio(audio: PreparedAudio, folder: Path) -> Path:
    if audio.suffix == ".webm":  # WebM commonly carries Opus; keep the audio and use a container that supports tags.
        dest = folder / "audio.ogg"
        try:
            await remux_webm(audio.path, dest)
        except (ProbeError, TimeoutError) as e:
            raise ListenError(502, "Не удалось подготовить аудио к сохранению") from e
    else:
        dest = folder / ("audio" + audio.suffix)
        try:
            await asyncio.to_thread(shutil.copyfile, audio.path, dest)
        except FileNotFoundError as e:
            raise ListenError(409, "Временный файл уже удалён. Скачайте его ещё раз.") from e
    return dest


async def _predownload(c: Choice) -> Path:
    """The local copy of the file (downloaded now, or already). Concurrent callers share one download; a user
    request joining a background one lifts it."""
    if c.local is not None and await asyncio.to_thread(c.local.is_file):
        await asyncio.to_thread(os.utime, c.local)  # in use: pruned last
        return c.local
    job = _fetching.get(c.ref)
    if job is None:
        assert c.candidate is not None
        prio = Priority(in_background())
        task = asyncio.create_task(_fetch_local(c.ref, c.candidate), context=priority_context(prio))
        job = _Job(task, prio, c.candidate)
        _fetching[c.ref] = job

        def done(t: asyncio.Task, _ref: str = c.ref) -> None:
            _fetching.pop(_ref, None)
            if not t.cancelled():
                t.exception()  # retrieved here: nobody may be awaiting it any more

        job.task.add_done_callback(done)
    elif not in_background():
        job.prio.foreground()
    c.local = await asyncio.shield(job.task)
    return c.local


async def _fetch_local(ref: str, cand: Candidate) -> Path:
    provider = svc.providers.get(cand.provider)
    if provider is None:
        raise ListenError(404, "Источник отключён")
    t0 = time.monotonic()
    root = get_settings().staging_dir / LOCAL_DIR
    await asyncio.to_thread(prune_local, root, _busy_dirs() - {_local_name(ref)})
    dest = root / _local_name(ref)
    try:
        await asyncio.to_thread(dest.mkdir, parents=True, exist_ok=True)
        path = await provider.fetch(cand, dest)
        if (await asyncio.to_thread(path.stat)).st_size == 0:
            raise ValueError("Источник вернул пустой файл")
    except (*EXTERNAL_ERRORS, ValueError, RuntimeError) as e:
        await asyncio.to_thread(shutil.rmtree, dest, True)
        raise ListenError(502, f"{cand.provider}: {e}") from e
    log.info("listen %s: local copy %s (%.1f s)", ref, path.name, time.monotonic() - t0)
    return path


def _local_name(ref: str) -> str:
    return hashlib.sha1(ref.encode()).hexdigest()[:16]


def copies_usage() -> tuple[int, int]:
    """What the server copies take: how many tracks and how many bytes."""
    root = get_settings().staging_dir / LOCAL_DIR
    count = total = 0
    if root.is_dir():
        for d in root.iterdir():
            if d.is_dir():
                sizes = [f.stat().st_size for f in d.iterdir() if f.is_file()]
                count += 1
                total += sum(sizes)
    return count, total


def prune_local(root: Path, busy: set[str], now: float | None = None) -> None:
    """Copies unused for `LOCAL_KEEP_S` go, and the least recently used ones while all of them take more than
    `LOCAL_MAX_BYTES`. Copies being downloaded (`busy` folder names) stay."""
    if not root.is_dir():
        return
    now = time.time() if now is None else now
    dirs: list[tuple[float, int, Path]] = []
    for d in root.iterdir():
        if d.name in busy or not d.is_dir():
            continue
        files = [f.stat() for f in d.iterdir() if f.is_file()]
        dirs.append((max((st.st_mtime for st in files), default=0.0), sum(st.st_size for st in files), d))
    total = sum(size for _, size, _ in dirs)
    for used, size, d in sorted(dirs, key=lambda x: x[0]):
        if now - used < LOCAL_KEEP_S and total <= LOCAL_MAX_BYTES:
            break
        shutil.rmtree(d, ignore_errors=True)
        total -= size


def _same_file(a: Candidate | None, b: Candidate | None) -> bool:
    # the heard file's track page check replaces the candidate with an enriched one: still the same file
    return a is not None and b is not None and (a.provider, a.provider_id) == (b.provider, b.provider_id)


def _server_copy(c: Choice, *, background: bool, head: bool = False) -> _Copy:
    """The server copy of the picked file: being downloaded or on disk, else started now. A played track's request
    lifts a copy loaded ahead. `head`: only the start of the file is wanted for now (`HEAD_BYTES`); any other
    request has a copy that stopped there go on to the end."""
    cp = _copies.get(c.ref)
    if cp is not None and _same_file(cp.cand, c.candidate) and cp.failed is None and (
            not cp.done or cp.path.is_file()):
        if not head:
            cp.whole()
        if not background:
            cp.prio.foreground()
            _stir()
        return cp
    if cp is not None and cp.task is not None:
        cp.task.cancel()
    for ref in [r for r, old in _copies.items() if old.failed or (old.done and not old.path.is_file())]:
        del _copies[ref]
    assert c.candidate is not None
    cp = _Copy(c.candidate, get_settings().staging_dir / LOCAL_DIR / _local_name(c.ref) / COPY_NAME,
               Priority(background), limit=HEAD_BYTES if head else None)
    if not head:
        cp.go.set()
    cp.task = _spawn(_download_copy(c, cp), prio=cp.prio)
    _copies[c.ref] = cp
    _stir()
    return cp


def _kept_copy(c: Choice) -> tuple[str, int] | None:
    """Verify a completed copy left on disk (`COPY_NOTE`) and refresh its mtime (`prune_local` keeps it)."""
    assert c.candidate is not None
    if (kept := _read_kept_note(c.ref, c.candidate)) is None:
        return None
    path, media_type, size = kept
    os.utime(path)
    return media_type or "audio/mpeg", size


def _note_copy(cp: _Copy) -> None:
    (cp.path.parent / COPY_NOTE).write_text(json.dumps({"provider": cp.cand.provider, "provider_id": cp.cand.provider_id,
                                                        "media_type": cp.media_type, "size": cp.have}))


def _urgent() -> bool:
    """A copy of a played track is downloading."""
    return any(not cp.prio.background and not cp.settled() for cp in _copies.values())


def _stir() -> None:
    """Copies changed: wake those loaded ahead once no copy of a played track downloads."""
    global _calm
    if _calm is None:
        _calm = asyncio.Event()
    if _urgent():
        _calm.clear()
    else:
        _calm.set()


async def _yield_to_played(cp: _Copy) -> None:
    """A copy loaded ahead waits while a copy of a played track downloads."""
    while cp.prio.background and _urgent():
        _stir()
        assert _calm is not None
        with contextlib.suppress(TimeoutError):  # re-checked now and then: the copy may have been lifted meanwhile
            await asyncio.wait_for(_calm.wait(), CALM_RECHECK_S)


def _busy_dirs() -> set[str]:
    return ({_local_name(r) for r in _fetching}
            | {cp.path.parent.name for cp in _copies.values() if not cp.settled()})


async def _download_copy(c: Choice, cp: _Copy) -> None:
    """Download the file to its server copy from start to end. A connection the source drops midway is resumed
    from the byte it broke at; a copy loaded ahead pauses while one of a played track downloads."""
    t0 = time.monotonic()
    f = None
    try:
        if (kept := await asyncio.to_thread(_kept_copy, c)) is not None:
            cp.media_type, cp.size = kept
            cp.have = kept[1]
            cp.done = True
            return
        await asyncio.to_thread(prune_local, cp.path.parent.parent, _busy_dirs())
        await asyncio.to_thread(cp.path.parent.mkdir, parents=True, exist_ok=True)
        f = await asyncio.to_thread(open, cp.path, "wb", buffering=0)  # unbuffered: readers see every byte written
        drops = 0
        while not cp.done:
            if not _same_file(c.candidate, cp.cand):
                if cp.have:
                    raise ListenError(502, "Файл трека сменился")
                cp.cand = c.candidate  # the first file didn't open: the pick moved on to the next one
            resp, src = await open_stream(c, f"bytes={cp.have}-", allow_alternates=not cp.have and not c.heard)
            try:
                if not cp.have:
                    cp.cand = c.candidate
                if resp.status_code == 416:
                    raise ListenError(502, "Источник не отдаёт файл (HTTP 416)")
                if cp.have and ((span := _span(resp)) is None or span[0] != cp.have):
                    raise ListenError(502, "Источник не продолжил передачу с нужной позиции")
                if cp.size is None:
                    cp.size = _total_size(resp)
                    ctype = resp.headers.get("content-type", "").split(";")[0].strip().lower()
                    cp.media_type = ctype if ctype.startswith("audio/") else src.media_type
                    await cp.changed()
                async for chunk in _audio_chunks(resp):
                    await _yield_to_played(cp)
                    await asyncio.to_thread(_write_all, f, chunk)
                    cp.have += len(chunk)
                    drops = 0
                    await cp.changed()
                    if cp.limit is not None and cp.have >= cp.limit:
                        break  # the start is here: the source is let go of until the rest is wanted
            except (httpx.TransportError, TimeoutError) as e:
                if not cp.have:
                    raise ListenError(502, "Источник не отдал первые байты аудио") from e
                drops += 1
                if drops > COPY_RESUMES:
                    raise ListenError(502, f"Источник обрывает передачу файла: {e!r}") from e
                log.info("listen %s: upstream dropped at %d of %s bytes (%r), resuming", c.ref, cp.have, cp.size, e)
                continue
            finally:
                await resp.aclose()
            if not cp.have:
                raise ListenError(502, "Источник вернул пустой файл")
            if cp.limit is not None and cp.have >= cp.limit and (cp.size is None or cp.have < cp.size):
                try:  # stopped at the start: it goes on from this byte when the track is played or is the next one
                    await asyncio.wait_for(cp.go.wait(), HEAD_KEEP_S)
                except TimeoutError:
                    raise ListenError(503, "Начало файла не понадобилось") from None
                continue
            if cp.size is None or cp.have >= cp.size:
                cp.size = cp.have
                await asyncio.to_thread(_note_copy, cp)
                cp.done = True
        log.info("listen %s: server copy %d KB (%.1f s%s)", c.ref, cp.have // 1024, time.monotonic() - t0,
                 ", ahead" if cp.prio.background else "")
    except ListenError as e:
        cp.failed = e
    except (*EXTERNAL_ERRORS, ValueError, RuntimeError) as e:
        log.warning("listen %s: server copy failed: %r", c.ref, e)
        cp.failed = ListenError(502, f"Не удалось скачать файл: {e}")
    finally:
        if f is not None:
            f.close()
        if not cp.done and cp.failed is None:
            cp.failed = ListenError(503, "Загрузка файла прервана")
        _stir()
        await asyncio.shield(cp.changed())


async def _audio_chunks(resp: httpx.Response) -> AsyncIterator[bytes]:
    chunks = resp.aiter_raw()
    if first := await asyncio.wait_for(anext(chunks, b""), FIRST_AUDIO_S):
        yield first
    async for chunk in chunks:
        yield chunk


def _write_all(f, data: bytes) -> None:
    view = memoryview(data)
    while view:
        view = view[f.write(view):]


def _total_size(resp: httpx.Response) -> int | None:
    """The whole file's size: from Content-Range of a 206, from Content-Length of a 200."""
    if resp.status_code == 206:
        total = resp.headers.get("content-range", "").rpartition("/")[2]
        return int(total) if total.isdigit() else None
    length = resp.headers.get("content-length", "")
    return int(length) if length.isdigit() else None


def _byte_range(header: str | None, size: int) -> tuple[int, int] | Literal[False] | None:
    """The client's single `bytes=` range as (first, last); None: the whole file; False: not satisfiable."""
    spec = (header or "").strip()
    if not spec.startswith("bytes=") or "," in spec:
        return None
    a, sep, b = spec.removeprefix("bytes=").strip().partition("-")
    try:
        if not sep:
            return None
        if not a:  # the last `b` bytes
            n = int(b)
            return (max(size - n, 0), size - 1) if n > 0 and size else False
        first, last = int(a), int(b) if b else size - 1
    except ValueError:
        return None
    if first >= size or last < first:
        return False
    return first, min(last, size - 1)


async def _from_copy(c: Choice, cp: _Copy, range_header: str | None, *, foreground: bool) -> Media | None:
    """The answer from the server copy; None when the range lies far past what it has (the upstream serves it)."""
    if cp.done:
        await asyncio.to_thread(os.utime, cp.path)  # in use: pruned last
        return Media(c, path=cp.path, media_type=cp.media_type)
    if cp.size is None:
        return None
    rng = _byte_range(range_header, cp.size)
    if rng is False:
        return Media(c, status=416, headers={"content-range": f"bytes */{cp.size}"})
    first, last = rng or (0, cp.size - 1)
    if first > cp.have + SEEK_WAIT_BYTES:
        return None
    headers = {"content-length": str(last - first + 1)}
    if rng:
        headers["content-range"] = f"bytes {first}-{last}/{cp.size}"
    return Media(c, body=_read_copy(c, cp, first, last, foreground=foreground), status=206 if rng else 200,
                 headers=headers, media_type=cp.media_type)


async def _read_copy(c: Choice, cp: _Copy, first: int, last: int, *, foreground: bool) -> AsyncIterator[bytes]:
    """Bytes `first`..`last` of the server copy as they arrive; when the copy fails, the rest from the upstream."""
    pos = first
    if foreground:
        cp.readers += 1
    f = None
    try:
        f = await asyncio.to_thread(open, cp.path, "rb")
        while pos <= last:
            if pos >= cp.have:
                await cp.until(lambda pos=pos: cp.have > pos or cp.settled())
                if pos >= cp.have:
                    break
            data = await asyncio.to_thread(_read_at, f, pos, min(COPY_CHUNK, cp.have - pos, last + 1 - pos))
            if not data:
                break
            yield data
            pos += len(data)
    finally:
        if f is not None:
            f.close()
        if foreground:
            cp.readers -= 1
            if not cp.readers and not cp.settled():
                cp.prio.background = True  # nobody plays it any more (a skip): a played track's copy goes first
                _stir()
    if pos <= last and _same_file(c.candidate, cp.cand):
        resp, _ = await open_stream(c, f"bytes={pos}-{last}", allow_alternates=False)
        await _require_offset(resp, pos)
        async for chunk in _relay(c, resp):
            yield chunk


def _read_at(f, pos: int, n: int) -> bytes:
    f.seek(pos)
    return f.read(n)


def _upstream_media(c: Choice, resp: httpx.Response, src: StreamSource) -> Media:
    headers = {k: resp.headers[k] for k in ("content-length", "content-range") if k in resp.headers}
    ctype = resp.headers.get("content-type", "").split(";")[0].strip().lower()
    return Media(c, body=_relay(c, resp), status=resp.status_code, headers=headers,
                 media_type=ctype if ctype.startswith("audio/") else src.media_type, close=resp.aclose)


async def _relay(c: Choice, resp: httpx.Response) -> AsyncIterator[bytes]:
    """The upstream body; a connection the source drops midway is resumed from the byte it broke at."""
    span = _span(resp)
    pos = span[0] if span else 0
    drops = 0
    try:
        while True:
            try:
                async for chunk in resp.aiter_raw():
                    pos += len(chunk)
                    drops = 0
                    yield chunk
                return
            except httpx.TransportError as e:
                drops += 1
                if span is None or drops > COPY_RESUMES:
                    raise
                log.info("listen %s: upstream dropped at byte %d (%r), resuming", c.ref, pos, e)
            await resp.aclose()
            resp, _ = await open_stream(c, f"bytes={pos}-{span[1]}", allow_alternates=False)
            await _require_offset(resp, pos)
    finally:
        await resp.aclose()


async def _require_offset(resp: httpx.Response, pos: int) -> None:
    span = _span(resp)
    if span is None or span[0] != pos:
        await resp.aclose()
        raise ListenError(502, "Источник не продолжил передачу с нужной позиции")


def _span(resp: httpx.Response) -> tuple[int, int] | None:
    """The bytes (first, last) of the file a response carries, when it says."""
    if resp.status_code == 206:
        rng = resp.headers.get("content-range", "").removeprefix("bytes ").partition("/")[0]
        a, _, b = rng.partition("-")
        return (int(a), int(b)) if a.isdigit() and b.isdigit() else None
    length = resp.headers.get("content-length", "")
    return (0, int(length) - 1) if resp.status_code == 200 and length.isdigit() and int(length) else None


def reset() -> None:
    """The wait of copies loaded ahead is made anew by the next event loop (app shutdown, tests)."""
    global _calm
    _calm = None


# a copy, since its last use: a home server has the room, and a track heard again (a pause, a replay a week later)
# comes from its disk, not from the source anew
LOCAL_KEEP_S = 30 * 86400


LOCAL_MAX_BYTES = 30 * 2**30


STREAM_SUFFIXES = {"audio/mpeg": ".mp3", "audio/mp4": ".m4a", "audio/ogg": ".ogg", "audio/webm": ".webm",
                   "audio/flac": ".flac"}


COPY_NAME = "stream"  # a server copy, in the folder of its ref under LOCAL_DIR


COPY_NOTE = "stream.json"  # beside a whole copy: which file it is — found again after a restart or a pick forgotten


COPY_CHUNK = 64 * 1024  # what a stream reads from a server copy at once


HEAD_BYTES = 512 * 1024  # the start of a track loaded ahead: some ten seconds of a heavy file, more of a light one


HEAD_KEEP_S = 20 * 60  # how long a copy stopped at its start waits for the rest to be wanted


COPY_RESUMES = 4  # a dropped upstream connection is resumed this many times in a row (with no progress between)


# A request this far past what a server copy has waits for it; a seek farther ahead goes to the upstream itself
SEEK_WAIT_BYTES = 2 * 2**20


CALM_RECHECK_S = 1.0  # a copy loaded ahead that waits looks again this often whether it still has to
