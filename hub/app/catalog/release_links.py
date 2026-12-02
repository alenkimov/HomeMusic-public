"""Recording links between a single or EP and the album it belongs to."""

from __future__ import annotations

import re
from collections.abc import Sequence, Set
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.catalog.identity import recording_evidence
from app.catalog.models import CatalogAlbum, CatalogTrack
from app.matching.normalize import normalize_artist, normalize_title, same_version, version_kind
from app.models import CatalogRelease, CatalogReleaseTrackLink, TrackApart

SHORT_RELEASES = {"single", "ep"}
_EDIT = re.compile(r"\b(single version|radio (?:edit|version))\b", re.I)
_EDIT_SUFFIX = re.compile(r"(?:\s*\(|\s+-\s+)([^()]*\b(?:radio (?:edit|version)|single version)\b)[\s)]*$", re.I)
_A_CAPPELLA = re.compile(r"[\s\-–—([]+(a\s*cap{1,2}ella)(?:\s+version)?[\s)\]]*$", re.I)
_TYPES = {"remix", "live", "acoustic", "instrumental", "extended", "edit", "demo", "sped up", "slowed"}


@dataclass(frozen=True)
class Match:
    track: CatalogTrack
    album_track: CatalogTrack
    weight: int
    label: str | None = None


def _name_version(track: CatalogTrack) -> tuple[str, str | None]:
    name = track.title
    if marker := _A_CAPPELLA.search(name):
        return normalize_title(name[:marker.start()]).text, "a cappella"
    if marker := _EDIT_SUFFIX.search(name):
        return normalize_title(name[:marker.start()]).text, marker[1].casefold()[:64]
    title = normalize_title(name)
    if title.version and (_EDIT.search(title.version) or version_kind(title.version) in _TYPES):
        return title.text, title.version[:64]
    return title.text, None


def recording_keys(album: CatalogAlbum) -> set[str]:
    keys = set()
    for track in album.tracks or []:
        if title := _name_version(track)[0]:
            keys.add(f"title:{title}")
        keys.add(track.ref)
        if track.verified_audio_ref:
            keys.add(track.verified_audio_ref)
        if track.spotify_id:
            keys.add(f"sp:{track.spotify_id}")
        if track.isrc:
            keys.add(f"isrc:{track.isrc.upper()}")
    return keys


def _artists(track: CatalogTrack) -> set[str]:
    return {name for artist in (*track.artists, track.artist, *normalize_title(track.title).featured)
            if (name := normalize_artist(artist).text)}


def recording_weight(a: CatalogTrack, b: CatalogTrack) -> int:
    evidence = recording_evidence(a, b)
    if evidence.conflicts:
        return 0
    title_a, label_a = _name_version(a)
    title_b, label_b = _name_version(b)
    if not same_version(label_a, label_b) or bool(label_a) != bool(label_b):
        return 0
    if evidence.same_recording:
        return 12 if evidence.same_ref else 10
    if evidence.same_code or evidence.duration_delta is None:
        return 0
    if title_a == title_b and label_a == label_b and (artists := _artists(a)):
        peers = _artists(b)
        if artists == peers and (label_a not in {"remix", "live", "edit"} or len(artists) > 1):
            return 4 if evidence.duration_delta == 0 else 3
        if (label_a and (kind := version_kind(label_a)) in {"remix", "live"} and label_a != kind
                and (artists <= peers or peers <= artists) and peers):
            return 3
    return 0


def matches(album: CatalogAlbum, single: CatalogAlbum) -> list[Match]:
    if (album.record_type != "album" or single.record_type not in SHORT_RELEASES
            or normalize_artist(album.artist).text != normalize_artist(single.artist).text):
        return []
    originals = [t for t in album.tracks or [] if not t.album_bonus]
    tracks = single.tracks or []
    if not originals or not tracks or (single.nb_tracks is not None and len(tracks) != single.nb_tracks):
        return []
    result = []
    for track in tracks:
        same = [(weight, target) for target in originals if (weight := recording_weight(target, track))]
        top = max((weight for weight, _ in same), default=0)
        linked = [target for weight, target in same if weight == top]
        if len(linked) == 1:
            result.append(Match(track, linked[0], top))
            continue
        stem, label = _name_version(track)
        if len(linked) > 1 or not stem or not label:
            return []
        versions = [target for target in originals if _name_version(target) == (stem, None)
                    and _artists(target) & _artists(track)]
        if len(versions) != 1:
            return []
        result.append(Match(track, versions[0], 1, label))
    return result


async def match_editions(s: AsyncSession, album: CatalogAlbum, rows: list[CatalogRelease]) -> list[list[Match]]:
    from app.catalog import corrections, registry

    if any(row.album_json is None for row in rows):
        return []
    singles = await corrections.albums(s, [registry.edition_snapshot(row) for row in rows])
    pairs = [matches(album, single) for single in singles]
    return pairs if all(pairs) else []


async def links(s: AsyncSession, release_ids: Sequence[int]) -> dict[int, dict[str, CatalogReleaseTrackLink]]:
    result: dict[int, dict[str, CatalogReleaseTrackLink]] = {}
    if release_ids:
        rows = await s.scalars(select(CatalogReleaseTrackLink).where(CatalogReleaseTrackLink.release_id.in_(release_ids)))
        for row in rows:
            result.setdefault(row.release_id, {})[row.track_ref] = row
    return result


async def recording_aliases(s: AsyncSession, refs: Set[str]) -> dict[str, list[str]]:
    if not refs:
        return {}
    relation = CatalogReleaseTrackLink
    anchors = select(relation.album_track_ref).where(
        relation.relation == "same", relation.album_track_ref.in_(refs) | relation.track_ref.in_(refs),
    )
    rows = await s.execute(select(relation.album_track_ref, relation.track_ref).where(
        relation.relation == "same", relation.album_track_ref.in_(anchors),
    ).order_by(relation.release_id))
    families: dict[str, set[str]] = {}
    for root, peer in rows:
        families.setdefault(root, {root}).add(peer)
    result: dict[str, list[str]] = {}
    for family in families.values():
        for ref in family & refs:
            result.setdefault(ref, []).extend(sorted(family - {ref}))
    return result


async def store(s: AsyncSession, release_id: int, pairs: list[Match]) -> None:
    from app.library import tracks

    bound = await tracks.tracks_by_refs(s, [ref for p in pairs for ref in (p.track.ref, p.album_track.ref)])
    for ref in {ref for p in pairs for ref in (p.track.ref, p.album_track.ref) if ref.startswith("lib:")}:
        if track := await tracks.by_ref(s, ref):
            bound[ref] = track
    for pair in pairs:
        original, version = bound.get(pair.album_track.ref), bound.get(pair.track.ref)
        if pair.label:
            original = original or await tracks.of_catalog(s, pair.album_track)
            version = version or await tracks.of_catalog(s, pair.track, exclude_id=original.id)
            if original.id == version.id:
                raise ValueError("У этих версий в Хабе один трек. Сначала проверьте его записи")
            await tracks.bind_refs(s, original, [pair.album_track.ref])
            await tracks.bind_refs(s, version, [pair.track.ref])
        if original is not None and version is not None and original.id != version.id:
            lo, hi = sorted((original.id, version.id))
            if await s.get(TrackApart, (lo, hi)):
                raise ValueError("Эти записи уже определены как отдельные песни")
        s.add(CatalogReleaseTrackLink(release_id=release_id, track_ref=pair.track.ref, album_track_ref=pair.album_track.ref,
                                      relation="version" if pair.label else "same", label=pair.label))
    await s.flush()
