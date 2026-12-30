"""Picks remembered for weeks (`catalog_cache`, key `listen:{ref}`), and the check of a file once it was
heard."""

from __future__ import annotations

import logging
from dataclasses import replace
from pathlib import Path

from pydantic import ValidationError

from app import relay
from app.catalog import corrections
from app.catalog.cache import cache_delete, cache_get, cache_set
from app.config import get_settings
from app.db import session_scope
from app.errors import EXTERNAL_ERRORS
from app.jobs.source_search import MAX_TRIES_PER_PROVIDER, search_provider
from app.library.files import main_of
from app.library.owned import find_owned
from app.listen.state import KEEP_S, SEARCH_LIMIT, Choice, _choices, _payload, _source_names, _spawn, _track_addresses
from app.listen_picks import pick_key
from app.matching.normalize import explicit_marker
from app.matching.select import needs_uncensored, same_recording, trusted_original
from app.providers.base import Candidate, TrackQuery
from app.services import svc

log = logging.getLogger(__name__)


def _forget_relayed(msg: dict) -> None:
    async def run() -> None:
        for key in await _track_addresses(msg["ref"]):
            _choices.pop(key, None)

    _spawn(run())


async def _library_file(query: dict) -> tuple[Path | None, str | None, int | None]:
    """The owned file of this track, its Navidrome song id, and its known bitrate."""
    async with session_scope() as s:
        t = await find_owned(s, artist=query["artist"], title=query["title"], duration_s=query.get("duration_s"),
                             isrc=query.get("isrc"), catalog_ref=query.get("catalog_ref"))
        rel, nd_song_id, track_id = (t.path, t.nd_song_id, t.id) if t else (None, None, None)
        main = await main_of(s, track_id) if rel and track_id is not None else None
        kbps = main.bitrate_kbps if main is not None else None
    path = get_settings().library_dir / rel if rel else None
    return (path, nd_song_id, kbps) if path and path.is_file() else (None, None, None)


async def _after_heard(c: Choice) -> None:
    """Check the heard file on its track page (hitmoz: Explicit/Clean, version, real bitrate): a download takes
    it only if it still fits. One that doesn't is replaced, for the next listen, by a download-grade pick."""
    if not c.verified and c.candidate is not None:
        cand = c.candidate
        provider = svc.providers.get(cand.provider)
        try:
            enriched = await provider.enrich(cand) if provider else None
        except (*EXTERNAL_ERRORS, ValueError) as e:
            log.info("listen %s: track page check failed: %r", c.ref, e)
            enriched = None
        if enriched is not None and c.candidate is cand:
            if _still_fits(c, enriched):
                c.candidate, c.verified = enriched, True
            else:
                log.info("listen %s: %s does not fit after its track page, picking again", c.ref, cand.page_url)
                await _repick(c, provider)
                return
    await _save(c)


def _still_fits(c: Choice, enriched: Candidate) -> bool:
    if not c.pquery:
        return True
    q = TrackQuery(**c.pquery)
    if q.explicit and enriched.explicit is False:
        return False  # the censored copy of an explicit track
    return same_recording(q, enriched, duration_tolerance_s=get_settings().cfg.matching.duration_tolerance_s)


async def _repick(c: Choice, provider) -> None:
    """A download-grade search (track pages of the top results) of the source the heard file came from; the best
    file is remembered for the next listen (the one playing now stays: a seek must hit the same file)."""
    assert c.pquery is not None
    cands, err = await search_provider(provider, TrackQuery(**c.pquery), 0, limit=SEARCH_LIMIT)
    cands = [cand for cand in cands if _still_fits(c, cand)]
    if err or not cands:
        await cache_delete(pick_key(c.ref))
        return
    best = cands[0]
    await _save(replace(c, candidate=best, alternates=cands[1:MAX_TRIES_PER_PROVIDER], source=None, heard=False,
                        verified=best.enriched, checking=None))


async def _save(c: Choice) -> None:
    if c.kind == "library":
        await cache_delete(pick_key(c.ref))
        return
    await cache_set(pick_key(c.ref), _payload(c), KEEP_S)


def _recording_matches(query: TrackQuery, candidate: Candidate) -> bool:
    """Require close duration (when both sides report one), matching credits/title/edition, and explicit parity."""
    cfg = get_settings().cfg.matching
    if not same_recording(query, candidate, duration_tolerance_s=cfg.duration_tolerance_s):
        return False
    explicit = candidate.explicit if candidate.explicit is not None else explicit_marker(candidate.title)
    if query.explicit is not None and explicit is not None and query.explicit != explicit:
        return False
    return True


def _same_recording(query: TrackQuery, candidate: Candidate) -> bool:
    """Strict match additionally requiring a trusted uncensored source for explicit Russian tracks."""
    if not _recording_matches(query, candidate):
        return False
    cfg = get_settings().cfg.matching
    return not needs_uncensored(query) or trusted_original(candidate, cfg)


def _outranked(provider: str, pquery: dict, sources: list[str]) -> bool:
    """The source order has changed since the pick: a source now ahead of the picked file's was not ahead of it
    then (the first source in order that has the track wins, those behind it were not asked)."""
    order = _source_names(pquery)
    ahead = order[: order.index(provider)] if provider in order else order
    asked = sources[: sources.index(provider)] if provider in sources else sources
    return not set(ahead) <= set(asked)


async def _remembered(ref: str, *, library: bool = True) -> Choice | None:
    """The remembered pick (without an opened link); an owned track plays from the library instead."""
    try:
        d = await cache_get(pick_key(ref))
        if not d or d.get("kind") != "full":
            return None
        cand = Candidate(**d["candidate"]) if d.get("candidate") else None
        c = Choice(ref, "full", d["artist"], d["title"], d.get("duration_s"), candidate=cand,
                   alternates=[Candidate(**a) for a in d.get("alternates") or []], query=d.get("query"),
                   pquery=d.get("pquery"), recording=d.get("recording"), heard=bool(d.get("heard")),
                   verified=bool(d.get("verified")))
        if c.pquery and c.recording is None:
            c.recording = (await _track_addresses(ref))[0]
    except (ValidationError, ValueError, KeyError, TypeError) as e:
        log.warning("listen %s: remembered pick unreadable: %r", ref, e)
        return None
    if c.kind == "full" and c.candidate is None:
        return None
    if c.candidate is not None and c.pquery:
        query = TrackQuery.model_validate(c.pquery)
        if library:
            async with session_scope() as s:
                updated = await corrections.query(s, ref, query)
            if updated != query:
                return None
        if (not _recording_matches(query, c.candidate)
                or _outranked(c.candidate.provider, c.pquery, d.get("sources") or [])):
            return None
        c.alternates = [a for a in c.alternates if _recording_matches(query, a)]
    if library and c.query:
        path, nd_song_id, bitrate_kbps = await _library_file(c.query)
        if path:
            return Choice(ref, "library", c.artist, c.title, c.duration_s, path=path, nd_song_id=nd_song_id,
                          bitrate_kbps=bitrate_kbps, query=c.query)
    return c


def _register() -> None:
    relay.on("forget")(_forget_relayed)


_register()
