"""Loading ahead: the tracks on a user's screen picked in the background (`prefetch`), and the next ones of a
queue opened and copied (`load_ahead`)."""

from __future__ import annotations

import asyncio
import logging
import time
from pathlib import Path

from app import light
from app.errors import EXTERNAL_ERRORS
from app.events import bus
from app.listen.copies import _predownload, _server_copy, _uses_local_copy
from app.listen.resolve import _opens, _usable, choose
from app.listen.state import (
    FORMATS,
    Choice,
    ListenError,
    RecordingUnavailable,
    _choices,
    _copies,
    _fetching,
    _inflight,
    _missed,
    _spawn,
)
from app.net import Priority, priority_context

log = logging.getLogger(__name__)


_wanted: dict[int, list[str]] = {}  # user id -> refs on their screen still to pick, top first


_wake: asyncio.Event | None = None


_workers: list[asyncio.Task] = []


def _plays(media_type: str, cant: frozenset[str]) -> bool:
    return FORMATS.get(media_type) not in cant


def _library_ident(path: Path) -> str:
    st = path.stat()
    return f"lib|{path}|{st.st_size}|{st.st_mtime_ns}"


def _file_ident(c: Choice) -> str:
    """What identifies the bytes of the picked file (the light copy is made from its server copy)."""
    cand = c.candidate
    return f"{c.ref}|{cand.provider}:{cand.provider_id}" if cand else f"{c.ref}|{c.kind}"


def _light_encoding(cant: frozenset[str]) -> light.Encoding:
    return light.AAC if "ogg" in cant else light.OPUS


async def _playable_encoding(src: Path, ident: str, can: frozenset[str]) -> light.Encoding:
    """What a file the player cannot play is made into: Opus is put into MP4 as it is where the player plays that."""
    if "opus-mp4" in can and await light.codec(src, ident) == "opus":
        return light.OPUS_MP4
    return light.PLAYABLE


async def _light_source(c: Choice) -> tuple[Path, str] | None:
    """The file the light copy of a pick is made from, ready to be read (a catalog track: its server copy is loaded
    in the background first); None: nothing to make (a preview, a copy that did not load)."""
    if c.kind == "library" and c.path is not None:
        return c.path, _library_ident(c.path)
    if c.kind != "full":
        return None
    if _uses_local_copy(c):
        await _predownload(c)
        return (c.local, _file_ident(c)) if c.local is not None else None
    cp = _server_copy(c, background=True)
    await cp.until(cp.settled)
    return (cp.path, _file_ident(c)) if cp.done else None


async def _make_ahead_copy(c: Choice, cant: frozenset[str], can: frozenset[str], bitrate_kbps: int | None = None) -> None:
    """Prepare the next queue track: a playable copy if `cant` rejects its format, else its mobile light copy."""
    kbps = bitrate_kbps if bitrate_kbps is not None else c.bitrate_kbps
    try:
        src = await _light_source(c)
        if src is None:
            return
        cp = _copies.get(c.ref)
        media_type = cp.media_type if cp is not None and cp.path == src[0] else local_media_type(src[0])
        if cant and not _plays(media_type, cant):
            enc = await _playable_encoding(*src, can)
        else:
            enc = _light_encoding(cant)
        if (task := light.ensure(*src, enc=enc, kbps=kbps)) is not None:
            await task
    except asyncio.CancelledError:
        raise
    except (*EXTERNAL_ERRORS, RuntimeError) as e:
        log.info("listen %s: no copy ahead: %r", c.ref, e)


def local_media_type(path: Path) -> str:
    return LOCAL_MEDIA_TYPES.get(path.suffix.lower(), "audio/mpeg")


def prefetch(user_id: int, refs: list[str]) -> int:
    """The catalog tracks on this user's screen, top first: their files are picked in the background. Replaces
    the user's previous list (tracks that scrolled away are dropped). Returns how many are still to pick."""
    global _wake
    if _wake is None:
        _wake = asyncio.Event()
    if not _workers:
        for _ in range(PREFETCH_WORKERS):
            _workers.append(asyncio.create_task(_worker(), context=priority_context(Priority(True))))
    todo = [r for r in dict.fromkeys(refs) if not _ready(r)][:PREFETCH_MAX]
    if todo:
        _wanted[user_id] = todo
        _wake.set()
    else:
        _wanted.pop(user_id, None)
    return len(todo)


def _ready(ref: str) -> bool:
    """Picked and opened already, being picked, or recently not found."""
    if ref in _inflight or _missed.get(ref, 0) > time.monotonic():
        return True
    hit = _choices.get(ref)
    return bool(hit and hit.fresh() and _usable(hit)
                and (hit.kind != "full" or hit.source is not None or hit.local is not None))


def _next_wanted() -> tuple[int, str] | None:
    """The next ref to pick; users take turns."""
    while _wanted:
        uid = next(iter(_wanted))
        refs = _wanted.pop(uid)
        while refs:
            ref = refs.pop(0)
            if not _ready(ref):
                if refs:
                    _wanted[uid] = refs
                return uid, ref
    return None


async def _worker() -> None:
    assert _wake is not None
    while True:
        wanted = _next_wanted()
        if wanted is None:
            _wake.clear()
            await _wake.wait()
            continue
        user_id, ref = wanted
        try:
            await _warm(ref, user_id)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("listen prefetch %s", ref)


async def _warm(ref: str, user_id: int) -> None:
    """Pick the file and open it once, so a tap streams at once."""
    try:
        c = await choose(ref, background=True)
        if c.kind == "full" and c.source is None and not await _opens(c):
            await choose(ref, background=True, stale=c)
    except ListenError as e:
        log.info("listen prefetch %s: %s", ref, e)
        _missed[ref] = time.monotonic() + (MISS_TTL_S if e.status == 404 else TRANSIENT_TTL_S)
        if isinstance(e, RecordingUnavailable):
            bus.publish(user_id, "recording", {"ref": ref, "unavailable": True})


def load_ahead(c: Choice, *, whole: bool, cant: frozenset[str] = frozenset(), can: frozenset[str] = frozenset(),
               bitrate_kbps: int | None = None) -> None:
    """A queue plays this pick soon: its file is opened and copied to the Hub's disk now, behind the copies of
    played tracks. `whole`: it plays next — all of it, plus its playable or mobile light copy; else only its start,
    enough for a switch to it to sound at once. A source with no plain HTTP audio has no start to take: its file is
    downloaded only when it plays next."""
    if c.kind == "full" and c.candidate is not None:
        if _uses_local_copy(c):
            if whole and c.ref not in _fetching:
                _spawn(_predownload(c), background=True)
        else:
            _server_copy(c, background=True, head=not whole)
    if whole:
        _spawn(_make_ahead_copy(c, cant, can, bitrate_kbps), background=True)


def reset() -> None:
    """The workers' wake-up is made anew by the next event loop (app shutdown, tests)."""
    global _wake
    _wake = None


MISS_TTL_S = 30 * 60  # the prefetch skips a track that was not found for this long


# Retry background searches sooner if a source failed (network, site down).
TRANSIENT_TTL_S = 60


PREFETCH_WORKERS = 3


PREFETCH_MAX = 40  # tracks per user


LOCAL_MEDIA_TYPES = {".mp3": "audio/mpeg", ".m4a": "audio/mp4", ".mp4": "audio/mp4", ".opus": "audio/ogg",
                     ".ogg": "audio/ogg", ".webm": "audio/webm", ".flac": "audio/flac", ".aac": "audio/aac",
                     ".wav": "audio/wav"}
