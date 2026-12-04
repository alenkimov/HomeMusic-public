"""Recording links between a single or EP and the album it belongs to."""

from __future__ import annotations

import re
from collections.abc import Sequence, Set
from dataclasses import dataclass
from typing import TYPE_CHECKING

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.catalog.identity import recording_evidence
from app.catalog.models import CatalogAlbum, CatalogTrack
from app.matching.normalize import clean_isrc, normalize_title, same_version, version_kind
from app.models import CatalogRelease, CatalogReleaseRef, CatalogReleaseTrackLink, Track, TrackApart

if TYPE_CHECKING:
    from app.library.artists import Reader

SHORT_RELEASES = {"single", "ep"}
SAME_REF_WEIGHT = 12
SAME_ISRC_WEIGHT = 10
_EDIT = re.compile(r"\b(single version|radio (?:edit|version))\b", re.I)
_EDIT_SUFFIX = re.compile(r"(?:\s*\(|\s+-\s+)([^()]*\b(?:radio (?:edit|version)|single version)\b)[\s)]*$", re.I)
_A_CAPPELLA = re.compile(r"[\s\-–—([]+(a\s*cap{1,2}ella)(?:\s+version)?[\s)\]]*$", re.I)
_TYPES = {"remix", "live", "acoustic", "instrumental", "extended", "edit", "demo", "sped up", "slowed"}
# a version named as such: «String Quintet Version», «Orchestral Version», «Версия 2026» — another recording of the
# song; not the album's own one («Album Version», «Original Version»)
_NAMED_VERSION = re.compile(r"\bversion\b|\bверси[яи]\b", re.I)
_SAME_AS_ALBUM = re.compile(r"\b(?:album|original|lp|main|explicit|clean|dirty)\s+version\b", re.I)
# the durations of one recording in two catalogs: rounded each its own way
SAME_DURATION_S = 1


@dataclass(frozen=True)
class Match:
    track: CatalogTrack
    album_track: CatalogTrack
    weight: int
    label: str | None = None


@dataclass(frozen=True)
class AttachmentEvidence:
    confirmed: bool = False
    missing_spotify_refs: frozenset[str] = frozenset()


def _name_version(track: CatalogTrack) -> tuple[str, str | None]:
    name = track.title
    if marker := _A_CAPPELLA.search(name):
        return normalize_title(name[:marker.start()]).text, "a cappella"
    if marker := _EDIT_SUFFIX.search(name):
        return normalize_title(name[:marker.start()]).text, marker[1].casefold()[:64]
    title = normalize_title(name)
    if title.version and (_EDIT.search(title.version) or version_kind(title.version) in _TYPES or (
            _NAMED_VERSION.search(title.version) and not _SAME_AS_ALBUM.search(title.version))):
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


def _nobody() -> Reader:
    from app.library.artists import NOBODY_KNOWN

    return NOBODY_KNOWN


def _credited(album: CatalogAlbum, single: CatalogAlbum, people: Reader) -> bool:
    """The album's artist is one of the release's: its main one, or another it or its tracks credit — a catalog may
    list a joint single under the other artist («New Day» of WE and Daniel Shake, under Daniel Shake on Deezer).
    Who is who is the Hub's (`people`): one artist under every name and record of theirs."""
    ours = people.main(album)
    return bool(ours) and (ours in people.credited(single) or any(ours in people.credited(t) for t in single.tracks or []))


def recording_weight(a: CatalogTrack, b: CatalogTrack, people: Reader | None = None) -> int:
    people = people or _nobody()
    evidence = recording_evidence(a, b, people=people)
    if evidence.conflicts:
        return 0
    title_a, label_a = _name_version(a)
    title_b, label_b = _name_version(b)
    if not same_version(label_a, label_b) or bool(label_a) != bool(label_b):
        return 0
    if evidence.same_recording:
        return SAME_REF_WEIGHT if evidence.same_ref else SAME_ISRC_WEIGHT
    if evidence.same_code or evidence.duration_delta is None:
        return 0
    if title_a == title_b and label_a == label_b and (artists := people.credited(a)):
        peers = people.credited(b)
        # one catalog credits the track to its main artist alone, another to everyone on it (Deezer's «WE», Spotify's
        # «WE, Daniel Shake»): the one within the other
        if (peers and (artists <= peers or peers <= artists)
                and (label_a not in {"remix", "live", "edit"} or len(artists | peers) > 1)):
            return 4 if evidence.duration_delta == 0 else 3
        if (label_a and (kind := version_kind(label_a)) in {"remix", "live"} and label_a != kind
                and (artists <= peers or peers <= artists) and peers):
            return 3
    return 0


def matches(album: CatalogAlbum, single: CatalogAlbum, people: Reader | None = None) -> list[Match]:
    """The single's tracks on the album, each the album's recording or a version of its song. `people`: the Hub's
    `artists.Reader` of the two (`artists.reader_of`) — without it, names alone tell who is who."""
    people = people or _nobody()
    if album.record_type != "album" or single.record_type not in SHORT_RELEASES or not _credited(album, single, people):
        return []
    originals = [t for t in album.tracks or [] if not t.album_bonus]
    tracks = single.tracks or []
    if not originals or not tracks or (single.nb_tracks is not None and len(tracks) != single.nb_tracks):
        return []
    result = []
    for track in tracks:
        same = [(weight, target) for target in originals if (weight := recording_weight(target, track, people))]
        top = max((weight for weight, _ in same), default=0)
        linked = [target for weight, target in same if weight == top]
        if len(linked) == 1:
            result.append(Match(track, linked[0], top))
            continue
        stem, label = _name_version(track)
        if len(linked) > 1 or not stem or not label:
            return []
        versions = [target for target in originals if _name_version(target) == (stem, None)
                    and people.credited(target) & people.credited(track)]
        if len(versions) != 1:
            return []
        result.append(Match(track, versions[0], 1, label))
    return result


async def match_editions(s: AsyncSession, album: CatalogAlbum, rows: list[CatalogRelease]) -> list[list[Match]]:
    from app.catalog import corrections, registry

    if any(row.album_json is None for row in rows):
        return []
    from app.library.artists import reader_of

    singles = await corrections.albums(s, [registry.edition_snapshot(row) for row in rows])
    people = await reader_of(s, [album, *singles])
    pairs = [matches(album, single, people) for single in singles]
    return pairs if all(pairs) else []


def _strong(pair: Match) -> bool:
    return pair.weight in (SAME_REF_WEIGHT, SAME_ISRC_WEIGHT)


def _proved(pair: Match) -> bool:
    """The single's track is the album's recording: the same reference or code; or the same name, the same artists
    and the same length to a second — a catalog without codes (Yandex) says no more, and a single's own edit of a
    song is never as long as the album's."""
    if _strong(pair):
        return True
    a, b = pair.track.duration_s, pair.album_track.duration_s
    return pair.weight >= 3 and a is not None and b is not None and abs(a - b) <= SAME_DURATION_S


def _fetchable(pair: Match) -> set[str] | None:
    """The Spotify recordings whose codes would prove the pair: those of its tracks that have no code. None: a
    track without a code is not Spotify's — nothing would prove it."""
    missing = [track for track in (pair.track, pair.album_track) if not clean_isrc(track.isrc)]
    if not missing or any(track.source != "sp" or not track.ref.startswith("sp:") for track in missing):
        return None
    return {track.ref for track in missing}


def _place(pair: Match) -> tuple[str, str | None]:
    """Where a single's track goes on the album: the album's recording, or a version of it, told by its label."""
    return pair.album_track.ref, pair.label.casefold() if pair.label is not None else None


def _missing_spotify_refs(groups: Sequence[Sequence[Match]], unknown: Set[str] = frozenset()) -> set[str] | None:
    """Of every catalog's copy of a release, matched to the album: the Spotify recordings whose codes are still
    wanted. A place on the album is proved by any copy that has its recording (`_proved`: by the same reference or
    code, or by name, artists and length — a Yandex single, which knows no codes, too); one not proved yet, by the
    codes of a copy's Spotify recordings. A new version of an album's song («Remix», «Sped Up») needs no proof: it
    is another recording, put with the one song of the album it is a version of (`matches`); several versions of
    one song («Dance Remixes») each in its own place. Empty: every place is proved. None: some place cannot be (a
    copy that matches no recording, or the album's recording twice; codes nobody has — `unknown`: Spotify said it
    has none)."""
    if not groups or any(not group or len({_place(pair) for pair in group}) != len(group) for group in groups):
        return None
    places: dict[tuple[str, str | None], list[Match]] = {}
    for group in groups:
        for pair in group:
            places.setdefault(_place(pair), []).append(pair)
    refs: set[str] = set()
    for (_, label), pairs in places.items():
        if label is not None or any(_proved(pair) for pair in pairs):
            continue
        wanted = [found for pair in pairs if (found := _fetchable(pair)) is not None and not found & unknown]
        if not wanted:
            return None
        refs.update(*wanted)
    return refs


def no_code_key(ref: str) -> str:
    """The cache's mark of a Spotify recording Spotify was asked the code of and has none (`app.tidy.spotify_isrc`)."""
    return f"sp:recording_isrc_missing:{ref[3:]}"


async def no_code(s: AsyncSession, refs: Set[str]) -> set[str]:
    """Of these Spotify recordings, those Spotify said it has no code of (lately: it is asked again later)."""
    from sqlalchemy import func

    from app.models import CatalogCache, utcnow

    if not refs:
        return set()
    keys = {no_code_key(ref): ref for ref in refs}
    fresh = CatalogCache.fetched_at + func.make_interval(0, 0, 0, 0, 0, 0, CatalogCache.ttl_s) >= utcnow()
    return {keys[key] for key in await s.scalars(select(CatalogCache.key).where(CatalogCache.key.in_(keys), fresh))}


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


async def _bound_tracks(s: AsyncSession, pairs: Sequence[Match]) -> dict[str, Track]:
    from app.library import tracks

    bound = await tracks.tracks_by_refs(s, [ref for p in pairs for ref in (p.track.ref, p.album_track.ref)])
    for ref in {ref for p in pairs for ref in (p.track.ref, p.album_track.ref) if ref.startswith("lib:")}:
        if track := await tracks.by_ref(s, ref):
            bound[ref] = track
    return bound


async def _separated(s: AsyncSession, original: Track | None, version: Track | None) -> bool:
    if original is None or version is None or original.id == version.id:
        return False
    lo, hi = sorted((original.id, version.id))
    return await s.get(TrackApart, (lo, hi)) is not None


async def attachment_evidence(s: AsyncSession, album: CatalogAlbum, rows: Sequence[CatalogRelease],
                              groups: list[list[Match]]) -> AttachmentEvidence:
    from app.catalog import corrections

    ids = [row.id for row in rows]
    if not groups or await links(s, ids):
        return AttachmentEvidence()
    canonical = {row.album_json["ref"] for row in rows if row.album_json}
    snapshots = (await s.execute(select(CatalogReleaseRef.release_id, CatalogReleaseRef.album_json).where(
        CatalogReleaseRef.release_id.in_(ids), CatalogReleaseRef.album_json.is_not(None),
        CatalogReleaseRef.ref.not_in(canonical), ~CatalogReleaseRef.ref.startswith("lib:"),
    ))).all()
    # a copy whose tracklist its catalog did not give (a Deezer release listed without tracks) says nothing of the
    # recordings: it neither proves nor gainsays
    told = [(ident, copy) for ident, snapshot in snapshots
            if (copy := CatalogAlbum.model_validate(snapshot)).tracks
            and (copy.nb_tracks is None or copy.nb_tracks == len(copy.tracks))]
    from app.library.artists import reader_of

    alternatives = await corrections.albums(s, (copy for _, copy in told))
    people = await reader_of(s, [album, *alternatives])
    alternative_groups = [matches(album, alt, people) for alt in alternatives]
    positions = {ident: {pair.album_track.ref for pair in group} for ident, group in zip(ids, groups, strict=True)}
    if any({pair.album_track.ref for pair in group} != positions[ident]
           for (ident, _), group in zip(told, alternative_groups, strict=True)):
        return AttachmentEvidence()
    every = [*groups, *alternative_groups]
    missing = _missing_spotify_refs(every, await no_code(s, {
        ref for group in every for pair in group for ref in (pair.track.ref, pair.album_track.ref) if ref.startswith("sp:")}))
    if missing is None:
        return AttachmentEvidence()
    if missing:
        return AttachmentEvidence(missing_spotify_refs=frozenset(missing))
    pairs = [pair for group in [*groups, *alternative_groups] for pair in group]
    bound = await _bound_tracks(s, pairs)
    for pair in pairs:  # a listener said two recordings: not the album's one (a version is another anyway)
        if pair.label is None and await _separated(s, bound.get(pair.album_track.ref), bound.get(pair.track.ref)):
            return AttachmentEvidence()
    return AttachmentEvidence(confirmed=True)


async def store(s: AsyncSession, release_id: int, pairs: list[Match]) -> None:
    from app.library import tracks

    bound = await _bound_tracks(s, pairs)
    for pair in pairs:
        original, version = bound.get(pair.album_track.ref), bound.get(pair.track.ref)
        if pair.label:
            original = original or await tracks.of_catalog(s, pair.album_track)
            version = version or await tracks.of_catalog(s, pair.track, exclude_id=original.id)
            if original.id == version.id:
                raise ValueError("У этих версий в Хабе один трек. Сначала проверьте его записи")
            await tracks.bind_refs(s, original, [pair.album_track.ref])
            await tracks.bind_refs(s, version, [pair.track.ref])
        if await _separated(s, original, version):
            raise ValueError("Эти записи уже определены как отдельные песни")
        s.add(CatalogReleaseTrackLink(release_id=release_id, track_ref=pair.track.ref, album_track_ref=pair.album_track.ref,
                                      relation="version" if pair.label else "same", label=pair.label))
    await s.flush()
