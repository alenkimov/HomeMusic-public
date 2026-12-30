"""Listening before downloading (GET /api/listen): the file a download of a catalog track would pick, streamed
through the Hub with Range support.

The file is chosen the way the download pipeline does it (catalog meta → Cyrillic original → provider order →
search + rank). Picking it is what takes seconds, so it is kept off the tap:
- a pick is remembered for weeks (`catalog_cache`, key `listen:{ref}`): only the CDN link behind it expires, and
  that is renewed on the fly;
- the PWA names the tracks on the user's screen (`prefetch`) and the Hub picks them in the background, checking
  that the file opens. Background work yields to taps and downloads (`app.net.Priority`): a hitmoz request or a
  yt-dlp slot goes to a user request first;
- a tap that finds nothing ready searches all sources at once and takes the first one in source order that has
  the track. The stream itself opens the file; when it does not open, the next candidate takes over.
Ranking skips the track page (hitmoz: Explicit/Clean, real bitrate). Once the user has listened, the Hub checks
the chosen file in the background; a download of that ref tries the heard file first if the check passed.
Owned tracks play from the library. Catalog playback requires a full recording from a source.

A provider's file found in the Files tab of the search is listened to the same way, by its ref "file:<provider>:<id>"
(`remember_files`): no pick, the file itself, prefetched while on screen. A source that has no plain HTTP audio
(`streams = False`: SoundCloud, HLS) is listened to from a copy the Hub downloads first, kept for a few hours.

The stream of a picked file is served from its server copy (`_Copy`): the Hub downloads the whole file to its disk at
its own speed and the player reads the copy as it grows, so a CDN that drops the connection midway (googlevideo does)
is resumed by the Hub instead of reaching the player, and seeks and the next requests are served from disk. A copy for
the track being played goes first: copies loaded ahead (the app's precache, `X-HomeMusic-Prefetch`) wait while one
for a played track downloads.

What a queue plays next is loaded ahead (`load_ahead`, asked for by the web player with `GET /api/listen?ahead=`):
opening a source is what takes seconds (YouTube: some twenty), so a switch must find the file opened. The next
track is copied whole. The ones after it are opened and copied only as far as their start (`HEAD_BYTES`): a
listener who skips through the queue hears each at once, one who does not has cost the source next to nothing. A
copy stopped at its start goes on when the track is played or becomes the next one.

For a metered network the stream can be asked for the light variant (`quality="mobile"`, `app.light`): the Opus copy
of the file when it is heavy (the copy of a catalog track is made from its server copy). Copies are made ahead of
time (`warm_light`: a mix's songs, a wave's tracks); a stream that finds none ready waits a moment, then serves the
original and says so (`Media.variant`) while the copy is finished in the background.

A player says which formats it cannot play at all (`cant`: Safari of an iPhone and Ogg Opus) and what else it can
(`can`: «opus-mp4», Opus in MP4 — iOS 17 and later): a file in such a format is served as its copy, made from the
file on disk (a catalog track: its server copy, whole) and waited for — Opus put into MP4 as it is where the player
plays that (`light.OPUS_MP4`, a moment), else AAC (`light.PLAYABLE`); the next track of a queue gets its copy ahead
(`load_ahead`).
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from dataclasses import replace
from pathlib import Path

from app import light, relay
from app.catalog.cache import cache_delete
from app.errors import EXTERNAL_ERRORS
from app.listen import ahead, copies, state
from app.listen.ahead import (
    _file_ident,
    _library_ident,
    _light_encoding,
    _light_source,
    _playable_encoding,
    _plays,
    _wanted,
    _workers,
    local_media_type,
)
from app.listen.copies import _from_copy, _predownload, _server_copy, _upstream_media, _uses_local_copy
from app.listen.remembered import _after_heard, _remembered
from app.listen.resolve import _backup_choice, _ensure_sources, _source_lookups, choose
from app.listen.state import (
    FORMATS,
    Choice,
    ListenError,
    Media,
    _choices,
    _copies,
    _Copy,
    _defer_source,
    _fetching,
    _inflight,
    _missed,
    _source_backoff,
    _spawn,
    _tasks,
    _track_addresses,
    is_file_ref,
    open_stream,
)
from app.listen_picks import pick_key
from app.providers.base import Candidate

log = logging.getLogger(__name__)

HEARD_CHECK_WAIT_S = 10  # a download waits this long for the check of the file just heard
MOBILE = "mobile"  # the quality of a stream for a metered network (`light`)
CAN = {"opus-mp4"}  # what a player may say it can play besides (`can`)


def parse_cant(value: str | None) -> frozenset[str]:
    """`cant` of a request: «ogg,webm» — the formats known here, the rest ignored."""
    return frozenset(f for f in (value or "").split(",") if f in FORMATS.values())


def parse_can(value: str | None) -> frozenset[str]:
    """`can` of a request: «opus-mp4» — what is known here, the rest ignored."""
    return frozenset(f for f in (value or "").split(",") if f in CAN)


async def open_media(ref: str, range_header: str | None, *, ahead: bool = False, quality: str | None = None,
                     cant: frozenset[str] = frozenset(), can: frozenset[str] = frozenset(),
                     record_heard: bool = True) -> Media:
    """The audio for the client's Range: the library file, a local copy, or the server copy of the picked file.
    `ahead`: the app loads a track of its queue ahead; its server copy waits for those of
    played tracks. `quality` "mobile": the light variant when the file is heavy (`app.light`). `cant`: the formats
    the player cannot play (`FORMATS`): a file in one of them comes as its copy (`can`: what that may be). A pick
    none of whose files opens is replaced by a new one (once). `record_heard=False` skips post-listen enrichment."""
    c = await choose(ref, background=ahead)
    searched_again = False
    while True:
        try:
            media = await _open_choice(c, range_header, ahead, quality == MOBILE, cant, can)
        except ListenError:
            # A range of a file already served must never become a range of another encoding.
            if c.candidate is None or (c.heard and range_header and not range_header.startswith("bytes=0-")):
                raise
            _defer_source(c, c.candidate)
            if backup := await _backup_choice(c):
                c = backup
                continue
            if searched_again:
                raise
            searched_again = True
            c = await choose(ref, background=ahead, stale=c)
        else:
            if not ahead and record_heard and media.status in (200, 206):
                _heard(c)
                _ensure_sources(c)
            return media


async def materialize_file(ref: str) -> tuple[Choice, Path, str, str]:
    """Resolve `ref` to a complete on-disk audio file without listener side-effects or DB Track creation.

    Returns `(choice, path, ident, media_type_hint)`.
    """
    c = await choose(ref)
    searched_again = False
    while True:
        try:
            if c.kind == "library":
                if c.path is None:
                    raise ListenError(404, "Файл трека не найден")
                return c, c.path, _library_ident(c.path), local_media_type(c.path)
            if _uses_local_copy(c):
                await _predownload(c)
                if c.local is None:
                    raise ListenError(502, "Источник не отдал аудио")
                return c, c.local, _file_ident(c), local_media_type(c.local)
            cp = _server_copy(c, background=False)
            cp.whole()
            await cp.until(cp.settled)
            if not cp.done:
                raise cp.failed or ListenError(502, "Источник не отдал аудио")
            return c, cp.path, _file_ident(c), cp.media_type
        except ListenError:
            if c.candidate is None:
                raise
            _defer_source(c, c.candidate)
            if backup := await _backup_choice(c):
                c = backup
                continue
            if searched_again:
                raise
            searched_again = True
            c = await choose(ref, stale=c)


async def _open_choice(c: Choice, range_header: str | None, ahead: bool, lite: bool, cant: frozenset[str],
                       can: frozenset[str]) -> Media:
    enc = _light_encoding(cant)
    if c.kind == "library" or _uses_local_copy(c):
        if c.kind == "library":
            assert c.path is not None
            path, ident, media = c.path, _library_ident(c.path), Media(c, path=c.path)
        else:
            await _predownload(c)
            assert c.local is not None
            path, ident = c.local, _file_ident(c)
            media = Media(c, path=path, media_type=local_media_type(path))
        if not _plays(local_media_type(path), cant):
            return await _playable(c, path, ident, lite, can)
        return await _lighten(c, media, path, ident, ahead, enc) if lite else media
    known = await light.cached(_file_ident(c), enc) if lite else None
    if known is not None and known[0] is not None:
        return _variant(c, known, enc)
    cp = _server_copy(c, background=ahead)
    await cp.until(lambda: cp.have > 0 or cp.settled() or (ahead and cp.size is not None))
    if not cp.have and (not ahead or cp.settled()):
        raise cp.failed or ListenError(502, "Источник не отдал аудио")
    if not _plays(cp.media_type, cant):
        cp.whole()  # the copy is made of the whole file
        await cp.until(cp.settled)
        if not cp.done:
            raise cp.failed or ListenError(502, "Источник не отдал аудио")
        return await _playable(c, cp.path, _file_ident(c), lite, can)
    variant = known[1] if known else light.PENDING
    if lite and known is None:
        media, variant = await _lighten_copy(c, cp, ahead, enc)
        if media is not None:
            return media
    if media := await _from_copy(c, cp, range_header, foreground=not ahead):
        return replace(media, variant=variant) if lite else media
    resp, src = await open_stream(c, range_header, allow_alternates=False)
    media = _upstream_media(c, resp, src)
    return replace(media, variant=light.PENDING) if lite else media


def _variant(c: Choice, hit: tuple[Path | None, str], enc: light.Encoding, original: Media | None = None) -> Media:
    path, variant = hit
    if path is not None:
        return Media(c, path=path, media_type=enc.media_type, variant=variant)
    assert original is not None
    return replace(original, variant=variant)


async def _playable(c: Choice, src: Path, ident: str, lite: bool, can: frozenset[str]) -> Media:
    """A file the player cannot play: its copy in a format it plays, waited for."""
    enc = await _playable_encoding(src, ident, can)
    try:
        path = await light.convert(src, ident, enc)
    except asyncio.CancelledError:
        raise
    except (*EXTERNAL_ERRORS, RuntimeError) as e:
        log.warning("listen %s: no playable copy of %s: %r", c.ref, src.name, e)
        raise ListenError(502, "Устройство не воспроизводит формат этого файла, а перекодировать его не получилось") from e
    # one and the same copy for every request of this player: as stable as an original for its cache
    return Media(c, path=path, media_type=enc.media_type, variant=light.ORIGINAL if lite else None)


async def _lighten(c: Choice, media: Media, src: Path, ident: str, ahead: bool, enc: light.Encoding) -> Media:
    """The answer for a light request when the file is on disk: its light copy, or `media` itself (light enough as
    it is, or the copy is not ready in time)."""
    hit = await light.get(src, ident, enc=enc, kbps=c.bitrate_kbps, wait_s=light.WAIT_AHEAD_S if ahead else light.WAIT_S)
    return _variant(c, hit, enc, media)


async def _lighten_copy(c: Choice, cp: _Copy, ahead: bool, enc: light.Encoding) -> tuple[Media | None, str]:
    """The same for a catalog track, whose file is the server copy: a live stream with an incomplete copy starts
    immediately and finishes the light copy in the background; prefetch requests wait for both."""
    ident = _file_ident(c)
    if not ahead and not cp.done:
        light.served_original(ident, enc)
        if not cp.settled():
            _spawn(_make_light(c, cp, enc), background=True)
        return None, light.PENDING
    wait_s = light.WAIT_AHEAD_S if ahead else light.WAIT_S
    t0 = time.monotonic()
    if ahead:
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(cp.until(cp.settled), wait_s)
    if cp.done:
        remaining = max(wait_s - (time.monotonic() - t0), 0.2) if ahead else wait_s
        hit = await light.get(cp.path, ident, enc=enc, kbps=c.bitrate_kbps, wait_s=remaining)
        if hit[0] is not None:
            return _variant(c, hit, enc), light.LIGHT
        return None, hit[1]
    light.served_original(ident, enc)
    if not cp.settled():
        _spawn(_make_light(c, cp, enc), background=True)
    return None, light.PENDING


async def _make_light(c: Choice, cp: _Copy, enc: light.Encoding) -> None:
    """Finish the light copy of a catalog track once its server copy is complete."""
    await cp.until(cp.settled)
    if cp.done and (task := light.ensure(cp.path, _file_ident(c), enc=enc, kbps=c.bitrate_kbps)) is not None:
        await task


def warm_light(refs: list[str]) -> None:
    """Make the light copies of these tracks in the background (a mix's songs, a wave's tracks), in order, so a
    stream asked for the light variant finds them ready. Songs of the library are `nd:<song>`."""
    _spawn(_warm_light(list(dict.fromkeys(refs))), background=True)


async def _warm_light(refs: list[str]) -> None:
    for ref in refs:
        try:
            c = await choose(ref, background=True)
            # Warm AAC first so iPhones (cant=ogg) get instant faststart .m4a copies.
            encs: list[light.Encoding] = [light.AAC, light.OPUS]
            if c.kind == "full":
                ident = _file_ident(c)
                encs = [enc for enc in encs if await light.cached(ident, enc) is None]
                if not encs:
                    continue
            if (src := await _light_source(c)) is None:
                continue
            for enc in encs:
                if (task := light.ensure(*src, enc=enc, kbps=c.bitrate_kbps)) is not None:
                    await task
        except asyncio.CancelledError:
            raise
        except (*EXTERNAL_ERRORS, RuntimeError) as e:
            log.info("listen %s: no light copy: %r", ref, e)


def _heard(c: Choice) -> None:
    if c.kind == "full" and not c.heard:
        c.heard = True
        c.checking = _spawn(_after_heard(c), background=True)


async def listened_candidate(ref: str | None) -> Candidate | None:
    """The file the user listened to for this catalog ref, if it passed the check (a download tries it first)."""
    if not ref:
        return None
    for key in await _track_addresses(ref):
        c = _choices.get(key)
        if c is None or not c.fresh():
            c = await _remembered(key, library=False)
        if c is None or c.kind != "full" or not c.heard:
            continue
        if c.checking is not None and not c.checking.done():
            await asyncio.wait([c.checking], timeout=HEARD_CHECK_WAIT_S)
        if c.verified:
            return c.candidate
    return None


async def forget(ref: str) -> None:
    """Drop the pick (the track has just been imported: the library file plays from now on). A provider's file
    stays: it is that file the user asks for. Done by the worker (a download), the api's memory of it goes too."""
    if is_file_ref(ref):
        return
    for key in await _track_addresses(ref):
        _choices.pop(key, None)
        await cache_delete(pick_key(key))

    if relay.role() == "worker":
        relay.send("forget", ref=ref)


async def file_candidate(ref: str) -> Candidate | None:
    """The provider's file behind a `file_ref` (a download of it from the player), if the search showed it."""
    c = _choices.get(ref)
    if c is None or not c.fresh():
        c = await _remembered(ref, library=False)
    return c.candidate if c is not None else None


async def reset() -> None:
    """Forget picks in memory, stop the prefetch and server copies, close the clients (app shutdown, tests)."""
    tasks = set([*_workers, *_tasks, *(j.task for j in [*_inflight.values(), *_fetching.values()])])
    for t in tasks:
        t.cancel()
    # Resolution may still be rolling back its DB session. Finish cancellation before
    # disposing the engine/closing clients; a second event-loop cancellation interrupts that cleanup.
    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)
    _workers.clear()
    _tasks.clear()
    _inflight.clear()
    _fetching.clear()
    _copies.clear()
    _choices.clear()
    _source_lookups.clear()
    _source_backoff.clear()
    _missed.clear()
    _wanted.clear()
    ahead.reset()
    copies.reset()
    light.reset()
    await state.close_media()
