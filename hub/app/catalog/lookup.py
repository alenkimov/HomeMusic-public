"""Search and match recordings across the catalogs available to the Hub."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Iterable, Mapping
from dataclasses import dataclass

from app.catalog.identity import recording_evidence, same_recording
from app.catalog.merged_records import combined_track
from app.catalog.models import ArtistPage, CatalogArtist, CatalogNotFound, CatalogTrack, SearchResults
from app.config import get_settings
from app.errors import EXTERNAL_ERRORS, ExternalError
from app.identity.recordings import CANDIDATE_S
from app.matching.normalize import clean_isrc, normalize_artist
from app.matching.score import MIN_TRACK_TITLE_SIMILARITY, artist_sim
from app.matching.select import Verdict, classify_scores, match_catalog
from app.providers.base import TrackQuery
from app.services import svc

log = logging.getLogger(__name__)

SOURCE_PRIORITY = {"sp": 0, "am": 1, "ym": 2, "mb": 3, "dz": 4}
SPOTIFY_SEARCH_LIMIT = 100


class CatalogUnavailable(ExternalError):
    """No queried catalog supplied a result. Callers can retry a failed lookup."""


def source_available(ref: str) -> bool:
    return {
        "sp": svc.spotify,
        "am": svc.apple,
        "ym": svc.yandex,
        "mb": svc.musicbrainz,
        "dz": svc.deezer,
    }.get(ref.partition(":")[0]) is not None


def preferred_refs(refs: Iterable[str]) -> list[str]:
    return sorted(dict.fromkeys(ref for ref in refs if source_available(ref)),
                  key=lambda ref: SOURCE_PRIORITY[ref.partition(":")[0]])


async def artist_page(refs: Iterable[str]) -> ArtistPage | None:
    for ref in preferred_refs(refs):
        try:
            return await svc.artist_page(ref)
        except (CatalogNotFound, *EXTERNAL_ERRORS, TypeError, ValueError, KeyError) as error:
            log.info("catalog artist %s unavailable: %r", ref, error)
    return None


async def _read[T](calls: Mapping[str, Awaitable[T]], *, timeout: float = 25) -> list[T]:
    async def one(source: str, call: Awaitable[T]) -> T:
        try:
            async with asyncio.timeout(timeout):
                return await call
        except (CatalogNotFound, *EXTERNAL_ERRORS, TypeError, ValueError, KeyError, RuntimeError) as error:
            log.info("catalog lookup %s failed: %r", source, error)
            raise

    results = await asyncio.gather(*(one(source, call) for source, call in calls.items()), return_exceptions=True)
    available = [result for result in results if not isinstance(result, BaseException)]
    if results and not available:
        raise CatalogUnavailable("Каталоги не ответили")
    return available


async def search(query: str, *, kinds: tuple[str, ...], limit: int = 10, timeout: float = 25) -> SearchResults:
    calls: dict[str, Awaitable[SearchResults]] = {}
    if svc.spotify is not None:
        calls["spotify"] = svc.spotify.search(query, kinds=kinds, limit=limit)
    if svc.apple is not None:
        calls["applemusic"] = svc.apple.search(query, kinds=kinds, limit=limit)
    if svc.yandex is not None:
        calls["yandex"] = svc.yandex.search(query)
    # Deezer is demoted from primary catalog search to avoid namesake clutter; keep only if no clean catalog is enabled.
    if not calls and svc.deezer is not None:
        calls["deezer"] = svc.deezer.search(query, kinds=kinds, limit=limit)
    try:
        found = await _read(calls, timeout=timeout)
    except CatalogUnavailable:
        if "deezer" in calls or svc.deezer is None:
            raise
        found = await _read({"deezer": svc.deezer.search(query, kinds=kinds, limit=limit)}, timeout=timeout)
    return SearchResults(**{
        kind + "s": [row for result in found for row in getattr(result, kind + "s")[:limit]]
        for kind in kinds
    })


async def track_page(query: str, offset: int, limit: int, *, timeout: float = 25) -> tuple[list[CatalogTrack], int | None]:
    calls: dict[str, Awaitable[tuple[list[CatalogTrack], int | None]]] = {}
    if svc.spotify is not None and offset < SPOTIFY_SEARCH_LIMIT:
        async def spotify_page() -> tuple[list[CatalogTrack], int | None]:
            # SpotAPI takes a limit and returns results starting at the beginning.
            end = min(SPOTIFY_SEARCH_LIMIT, offset + limit)
            result = await svc.spotify.search(query, kinds=("track",), limit=end)
            return result.tracks[offset:end], end if end < SPOTIFY_SEARCH_LIMIT and len(result.tracks) >= end else None

        calls["spotify"] = spotify_page()
    if svc.yandex is not None and not offset:
        async def yandex_page() -> tuple[list[CatalogTrack], None]:
            return (await svc.yandex.search(query)).tracks[:limit], None

        calls["yandex"] = yandex_page()
    if svc.apple is not None and not offset:
        apple = svc.apple

        async def apple_page() -> tuple[list[CatalogTrack], None]:
            return (await apple.search(query, kinds=("track",), limit=limit)).tracks[:limit], None

        calls["applemusic"] = apple_page()
    if not calls and svc.deezer is not None:
        calls["deezer"] = svc.deezer.search_track_page(query, offset, limit)
    try:
        pages = await _read(calls, timeout=timeout)
    except CatalogUnavailable:
        if "deezer" in calls or svc.deezer is None:
            raise
        pages = await _read({"deezer": svc.deezer.search_track_page(query, offset, limit)}, timeout=timeout)
    return ([track for rows, _ in pages for track in rows],
            min((next_ for _, next_ in pages if next_ is not None), default=None))


def named_artist(name: str, candidates: Iterable[CatalogArtist]) -> CatalogArtist | None:
    want = normalize_artist(name)
    for source in SOURCE_PRIORITY:
        matches = {row.ref: row for row in candidates if row.source == source
                   and artist_sim(want, normalize_artist(row.name)) == 1}
        if len(matches) == 1:
            return next(iter(matches.values()))
    return None


@dataclass(frozen=True)
class TrackMatch:
    verdict: Verdict
    track: CatalogTrack
    score: float


def _same_code(q: TrackQuery, t: CatalogTrack, credited: list[str]) -> bool:
    evidence = recording_evidence(q, t, credited=credited, tolerance=CANDIDATE_S)
    return evidence.same_code and evidence.same_recording


def best_track_match(q: TrackQuery, tracks: list[CatalogTrack], credited: list[str]) -> TrackMatch | None:
    cfg = get_settings().cfg.matching
    evidence = {t.ref: recording_evidence(q, t, credited=credited, tolerance=CANDIDATE_S) for t in tracks}
    candidates = [t for t in tracks if evidence[t.ref].artist_similarity >= cfg.artist_min_ratio
                  and not (set(evidence[t.ref].conflicts) - {"duration"})]
    coded = [t for t in tracks if evidence[t.ref].same_code and evidence[t.ref].same_recording]
    if len(coded) == 1:
        return TrackMatch("auto", coded[0], 1.0)
    scored = [(t, score) for t, score in match_catalog(
        credited[0], q.title, candidates, album=q.album, duration=q.duration_s, version=q.version
    ) if score.title >= MIN_TRACK_TITLE_SIMILARITY]
    if not scored:
        return None
    track, score = scored[0]
    verdict = classify_scores([s.total for _, s in scored], cfg)
    if verdict == "auto" and (delta := evidence[track.ref].duration_delta) is not None and delta > cfg.duration_tolerance_s:
        verdict = "confirm"
    return TrackMatch(verdict, track, score.total)


async def match_track(q: TrackQuery, *, credited: list[str] | None = None) -> TrackMatch | None:
    names = credited or [q.artist]
    artist = names[0]
    calls = {}
    if (sp := svc.spotify) is not None:
        async def spotify_tracks() -> list[CatalogTrack]:
            return (await sp.search(f"{artist} {q.title}", kinds=("track",), limit=10)).tracks

        calls["spotify"] = spotify_tracks()
    if svc.apple is not None:
        calls["applemusic"] = svc.apple.search_tracks(artist, q.title, limit=10)
    if svc.yandex is not None:
        calls["yandex"] = svc.yandex.search_tracks(artist, q.title, limit=10)
    async def deezer_tracks() -> list[CatalogTrack]:
        dz = svc.deezer
        if dz is None:
            return []
        if code := clean_isrc(q.isrc):
            try:
                track = await dz.get_track_by_isrc(code)
            except (CatalogNotFound, *EXTERNAL_ERRORS) as error:
                log.info("Deezer ISRC lookup failed: %r", error)
            else:
                if track is not None and _same_code(q, track, names):
                    return [track]
        return await dz.search_tracks(artist, q.title, limit=10)

    if not calls and svc.deezer is not None:
        calls["deezer"] = deezer_tracks()

    try:
        found = await _read(calls)
    except CatalogUnavailable:
        if "deezer" in calls or svc.deezer is None:
            raise
        found = await _read({"deezer": deezer_tracks()})
    matches = [match for shelf in found if (match := best_track_match(q, shelf, names)) is not None]
    levels = {"auto": 2, "confirm": 1, "not_found": 0}
    best = max(matches, key=lambda m: (levels[m.verdict], m.score, -SOURCE_PRIORITY[m.track.source]), default=None)
    if best is None or best.verdict != "auto":
        return best

    peers = [m.track for m in matches if m is not best and same_recording(best.track, m.track)]
    return TrackMatch(best.verdict, combined_track([best.track, *peers]), best.score) if peers else best
