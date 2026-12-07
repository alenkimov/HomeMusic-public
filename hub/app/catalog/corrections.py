"""Verify disputed dates and track versions while retaining the provider snapshots."""

from __future__ import annotations

import asyncio
import logging
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date
from itertools import chain
from typing import Any, Literal
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.catalog import itunes
from app.catalog.models import CatalogAlbum, CatalogCorrectionOut, CatalogNotFound, CatalogTrack, ReleaseDate
from app.errors import EXTERNAL_ERRORS
from app.library.artists import reader_of
from app.matching.normalize import clean_isrc, normalize_title, version_kind
from app.models.base import utcnow
from app.models.catalog import CatalogCorrection
from app.models.library import TrackCatalogRef
from app.providers.base import TrackQuery
from app.services import svc
from app.tidy import ai

log = logging.getLogger(__name__)
Position = tuple[int, int]


@dataclass(frozen=True)
class EvidenceTrack:
    title: str
    seconds: float | None = None
    codes: tuple[str, ...] = ()


@dataclass(frozen=True)
class Evidence:
    source: str
    url: str
    title: str
    artist: str
    tracks: dict[Position, EvidenceTrack]
    date: str = ""
    original: str = ""
    upc: str | None = None
    digital: bool = False


def _full(album: CatalogAlbum) -> dict[Position, CatalogTrack]:
    tracks = album.tracks or []
    positions = {(t.disc_no or 1, t.track_no): t for t in tracks if t.track_no}
    if len(positions) != len(tracks) or (album.nb_tracks and len(tracks) != album.nb_tracks):
        return {}
    return positions


def _credits(rows: list[dict]) -> str:
    return "".join((row.get("name") or (row.get("artist") or {}).get("name") or "") + row.get("joinphrase", "")
                   for row in rows)


def _mb(row: dict) -> Evidence:
    ident = str(UUID(row["id"]))
    media = row.get("media") or []
    tracks = {}
    for disc in media:
        for track in disc.get("tracks") or []:
            recording = track.get("recording") or {}
            ms = track.get("length") or recording.get("length")
            title = track.get("title") or recording.get("title")
            if title and track.get("position"):
                tracks[disc["position"], track["position"]] = EvidenceTrack(
                    title, ms / 1000 if ms else None, tuple(recording.get("isrcs") or ()),
                )
    return Evidence("musicbrainz", f"https://musicbrainz.org/release/{ident}", row["title"],
                    _credits(row.get("artist-credit") or []), tracks, row.get("date") or "",
                    (row.get("release-group") or {}).get("first-release-date") or "", row.get("barcode"),
                    bool(media and all(disc.get("format") == "Digital Media" for disc in media)))


def _apple(packet: dict) -> Evidence | None:
    rows = packet.get("rows") or []
    album = next((r for r in rows if r.get("wrapperType") == "collection"), None)
    if not album or not album.get("collectionId"):
        return None
    tracks = {(r.get("discNumber") or 1, r["trackNumber"]): EvidenceTrack(
                r["trackName"], r["trackTimeMillis"] / 1000 if r.get("trackTimeMillis") else None)
              for r in rows if r.get("kind") == "song" and r.get("trackName") and r.get("trackNumber")}
    return Evidence("itunes", f"https://music.apple.com/us/album/{int(album['collectionId'])}",
                    album["collectionName"], album["artistName"], tracks, (album.get("releaseDate") or "")[:10],
                    upc=packet.get("upc"), digital=True)


def _title(value: str) -> str:
    return normalize_title(value).text


def _variant(value: str) -> str | None:
    return version_kind(normalize_title(value).version)


def _claim(value: str) -> tuple[str, str] | None:
    name = normalize_title(value)
    variant = version_kind(name.version)
    return (variant, name.version.casefold()) if variant and name.version else None


def _day(value: str) -> date | None:
    try:
        return date.fromisoformat(value)
    except ValueError:
        return None


async def _pick(s: AsyncSession, album: CatalogAlbum, pos: Position, hints: list[tuple[Evidence, EvidenceTrack]],
                tagged: list[CatalogTrack]) -> tuple[Evidence, EvidenceTrack, str] | None:
    claims = {claim for title in [*(t.title for _, t in hints), *(t.title for t in tagged)] if (claim := _claim(title))}
    if not hints:
        return None
    if len(claims) == 1:
        return (*hints[0], "rule")
    kinds = {kind for kind, _ in claims}
    specific = {label for kind, label in claims if label != kind}
    if len(kinds) != 1 or len(specific) != 1 or len({e.source for e, _ in hints} | {t.source for t in tagged}) < 2:
        return None

    if not ai.available():
        return None
    label = next(iter(specific))
    question = {"id": 1, "album": album.title, "artist": album.artist, "position": list(pos),
                "options": [{"id": i, "source": e.source, "url": e.url, "title": t.title} for i, (e, t) in enumerate(hints)],
                "catalog_names": [t.title for t in tagged]}
    results = await ai.ask(s, await ai.Budget.of_month(s), "catalog_version", [question])
    for result in results:
        choice = result.get("choice")
        if result.get("sure") is True and type(choice) is int and 0 <= choice < len(hints):
            evidence, track = hints[choice]
            if (claim := _claim(track.title)) and claim[1] == label:
                return evidence, track, "ai"
    return None


def _align(album: CatalogAlbum, source: Evidence, people: Any) -> bool:
    """A reference catalog's record (MusicBrainz, iTunes) is of this release: its name, its artist — one here,
    under any name of theirs (`Reader.who`) — and its tracks."""
    if (_title(album.title) != _title(source.title)
            or people.who(source.artist) not in people.credited(album)):
        return False
    tracks = _full(album)
    if not tracks or not tracks.keys() <= source.tracks.keys() or len(source.tracks) - len(tracks) > 3:
        return False
    if set(sorted(source.tracks)[:len(tracks)]) != tracks.keys():
        return False
    timed = 0
    for pos, track in tracks.items():
        other = source.tracks[pos]
        if _title(track.title) != _title(other.title):
            return False
        if _variant(track.title) and _variant(track.title) != _variant(other.title):
            return False
        if track.duration_s and other.seconds:
            if abs(track.duration_s - other.seconds) > 4:
                return False
            timed += 1
        if (code := clean_isrc(track.isrc)) and other.codes and code not in map(clean_isrc, other.codes):
            return False
    return timed >= max(2, 3 * len(tracks) // 4)


async def _sources(album: CatalogAlbum, count: int, upc: str | None) -> list[Evidence]:
    async def brainz() -> list[Evidence]:
        if svc.musicbrainz is None:
            return []
        found = await svc.musicbrainz.editions(album.artist, album.title, count, upc)
        return [_mb(r) for r in found]

    async def apple() -> list[Evidence]:
        return [r for packet in await itunes.editions(album.artist, album.title, count, upc) if (r := _apple(packet))]

    async def bounded(source: str, read) -> list[Evidence]:
        try:
            async with asyncio.timeout(16):
                return await read()
        except (CatalogNotFound, *EXTERNAL_ERRORS, TypeError, ValueError, KeyError) as error:
            log.info("catalog evidence %s %s: %s", source, album.ref, type(error).__name__)
            return []

    mb, it = await asyncio.gather(bounded("musicbrainz", brainz), bounded("itunes", apple))
    return [*mb, *it]


def _out(row: CatalogCorrection) -> CatalogCorrectionOut:
    return CatalogCorrectionOut.model_validate(row, from_attributes=True)


def _candidate(ref: str, field: Literal["edition_date", "track_title", "isrc"], before: str, value: str, reason: str,
               source: str, url: str, audio_ref: str | None = None, *, by: str = "rule", original_date: str | None = None) -> dict:
    return {"ref": ref, "field": field, "before": before, "value": value, "reason": reason, "source": source,
            "url": url, "audio_ref": audio_ref, "original_date": original_date, "created_at": utcnow(), "by": by}


async def _write(s: AsyncSession, rows: list[dict]) -> list[tuple[str, str]]:
    if not rows:
        return []
    stmt = insert(CatalogCorrection)
    result = await s.execute(stmt.on_conflict_do_nothing().returning(CatalogCorrection.ref, CatalogCorrection.field),
                             list({(row["ref"], row["field"]): row for row in rows}.values()))
    return [tuple(row) for row in result]


async def remember_spotify_isrcs(s: AsyncSession, codes: dict[str, str]) -> None:
    await _write(s, [_candidate(ref, "isrc", "", code, "ISRC получен от Spotify для этой записи.",
                               "spotify", f"https://open.spotify.com/track/{ref[3:]}") for ref, code in codes.items()])


async def observe_dates(s: AsyncSession, albums: Iterable[CatalogAlbum]) -> None:
    await _write(s, [
        _candidate(a.ref, "edition_date", str(a.source_year), a.release_date.isoformat(),
                   "Яндекс передал год оригинала и точную дату этого издания отдельными полями.",
                   "yandex", f"https://music.yandex.ru/album/{a.id}")
        for a in albums if a.source == "ym" and a.source_year and a.release_date and a.release_date.year != a.source_year
    ])


async def reconcile(s: AsyncSession, albums: list[CatalogAlbum], *, limit: int = 3,
                    affected: set[str] | None = None) -> list[tuple[str, str]]:
    """Ask the reference catalogs only for unresolved, comparable editions."""

    people = await reader_of(s, albums)
    groups: dict[tuple[str, str, int], list[CatalogAlbum]] = defaultdict(list)
    for album in albums:
        if tracks := _full(album):
            groups[people.main(album), _title(album.title), len(tracks)].append(album)
    comparable = [copies for copies in groups.values() if len({a.source for a in copies}) >= 2
                  and (affected is None or any(a.ref in affected for a in copies))]
    corrected = {(p.ref, p.field) for p in await _get(s, [ref for copies in comparable for a in copies
                  for ref in (a.ref, *(t.ref for t in a.tracks or []))], active=False)}
    proposed = []
    for copies in comparable:
        if limit <= 0:
            break
        first = copies[0]
        by_pos: dict[Position, list[CatalogTrack]] = defaultdict(list)
        for copy in copies:
            for pos, track in _full(copy).items():
                by_pos[pos].append(track)
        repeated = set()
        for album in copies:
            names = set()
            for pos, track in sorted(_full(album).items()):
                title = _title(track.title)
                if title in names:
                    repeated.add(pos)
                names.add(title)
        disputed = {pos: tracks for pos, tracks in by_pos.items()
                    if len({_title(t.title) for t in tracks}) == 1 and (pos in repeated or any(_variant(t.title) for t in tracks))
                    and any(not _variant(t.title)
                            and (t.ref, "track_title") not in corrected for t in tracks)}
        years = {a.year for a in copies if a.year}
        dates = [a for a in copies if len(years) > 1 and (a.ref, "edition_date") not in corrected and a.upc]
        if not disputed and not dates:
            continue
        limit -= 1
        sources = await _sources(first, len(_full(first)), next((a.upc for a in copies if a.upc), None))
        for pos, tracks in disputed.items():
            hints = [(row, row.tracks[pos]) for row in sources if pos in row.tracks and _align(first, row, people)
                     and _claim(row.tracks[pos].title)]
            tagged = [t for t in tracks if _claim(t.title)]
            answer = await _pick(s, first, pos, hints, tagged)
            if answer is None:
                continue
            evidence, title, author = answer
            audio_ids = {t.ref for album in copies if _align(album, evidence, people)
                         and (t := _full(album).get(pos)) and t.source == "ym"
                         and _claim(t.title) == _claim(title.title)}
            audio_ref = next(iter(audio_ids)) if len(audio_ids) == 1 else None
            for album in copies:
                t = _full(album).get(pos)
                if t is None or _variant(t.title) or not _align(album, evidence, people) or (t.ref, "track_title") in corrected:
                    continue
                proposed.append(_candidate(t.ref, "track_title", t.title, title.title,
                                 f"Подтверждена версия трека на позиции {pos[1]} в совпадающем треклисте.",
                                 evidence.source, evidence.url, audio_ref, by=author))
        for album in dates:
            hits = [row for row in sources if row.source == "musicbrainz" and row.digital and row.upc
                    and row.upc.lstrip("0") == album.upc.lstrip("0") and len(row.tracks) == len(_full(album))
                    and _day(row.date) and _align(album, row, people)]
            provider_days = {peer.release_date.isoformat() for peer in copies if peer.release_date and peer.upc
                             and peer.upc.lstrip("0") == album.upc.lstrip("0")}
            if (hits and len({row.date for row in hits}) == 1 and hits[0].date[:4] != str(album.year)
                    and provider_days <= {hits[0].date}):
                choice = hits[0]
                proposed.append(_candidate(album.ref, "edition_date", str(album.year), choice.date,
                                 "Дата подтверждена совпадающим штрихкодом и треклистом цифрового издания.",
                                 choice.source, choice.url, original_date=choice.original or None))
    return await _write(s, proposed)


async def _get(s: AsyncSession, refs: Iterable[str], *, active: bool = True) -> list[CatalogCorrection]:
    keys = list(dict.fromkeys(refs))
    out = []
    for i in range(0, len(keys), 500):
        query = select(CatalogCorrection).where(CatalogCorrection.ref.in_(keys[i:i + 500]))
        out.extend(await s.scalars(query.where(CatalogCorrection.active) if active else query))
    return out


def _track(track: CatalogTrack, row: CatalogCorrection | None, code: CatalogCorrection | None = None) -> CatalogTrack:
    update = {}
    if row and track.title in (row.before, row.value):
        update.update(title=row.value, verified_audio_ref=row.audio_ref, corrections=[_out(row)])
    if code and track.source == "sp" and not clean_isrc(track.isrc):
        update["isrc"] = code.value
    return track.model_copy(update=update) if update else track


async def tracks(s: AsyncSession, source: Iterable[CatalogTrack]) -> list[CatalogTrack]:
    rows = list(source)
    edits = await track_edits(s, [t.ref for t in rows])
    return [_track(t, edits.get(t.ref)) for t in rows]


async def track_edits(s: AsyncSession, refs: list[str]) -> dict[str, CatalogCorrection]:
    edits = {r.ref: r for r in await _get(s, refs) if r.field == "track_title"}
    library = {int(ref[4:]): ref for ref in refs if ref.startswith("lib:") and ref[4:].isascii() and ref[4:].isdecimal()}
    if library:
        rows = await s.execute(select(TrackCatalogRef.track_id, CatalogCorrection).join(
            CatalogCorrection, CatalogCorrection.ref == TrackCatalogRef.ref,
        ).where(TrackCatalogRef.track_id.in_(library), CatalogCorrection.field == "track_title",
                CatalogCorrection.active).order_by(CatalogCorrection.ref))
        groups: dict[int, list[CatalogCorrection]] = defaultdict(list)
        for track_id, row in rows:
            groups[track_id].append(row)
        for track_id, rows in groups.items():
            if len({(row.value, row.audio_ref) for row in rows}) == 1:
                edits[library[track_id]] = rows[0]
    return edits


async def query(s: AsyncSession, ref: str, original: TrackQuery) -> TrackQuery:
    row = (await track_edits(s, [ref])).get(ref)
    if row and original.title in (row.before, row.value):
        data = {"title": row.value}
        if row.audio_ref and row.audio_ref.startswith("ym:"):
            data["yandex_id"] = row.audio_ref[3:]
        return original.model_copy(update=data)
    return original


async def albums(s: AsyncSession, source: Iterable[CatalogAlbum]) -> list[CatalogAlbum]:
    rows = list(source)
    edits = {(r.ref, r.field): r for r in await _get(s, chain((a.ref for a in rows),
                                                             (t.ref for a in rows for t in a.tracks or [])))}
    out = []
    for album in rows:
        data: dict = {}
        if ((row := edits.get((album.ref, "edition_date")))
                and (str(album.source_year or album.year) == row.before or str(album.release_date) == row.value)):
            day = date.fromisoformat(row.value)
            data.update(release_date=day, year=day.year, corrections=[_out(row)])
            original = row.original_date or (row.before if row.source == "yandex" else "")
            parts = original.split("-")
            if album.original_release is None and parts[0].isdecimal():
                numbers = [int(part) if part.isdecimal() else None for part in parts] + [None, None]
                data["original_release"] = ReleaseDate(year=numbers[0], month=numbers[1], day=numbers[2])
        if album.tracks is not None:
            data["tracks"] = [_track(t, edits.get((t.ref, "track_title")), edits.get((t.ref, "isrc"))) for t in album.tracks]
        out.append(album.model_copy(update=data) if data else album)
    return out
