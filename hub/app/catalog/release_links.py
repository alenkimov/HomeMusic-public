"""Recording links between a single or EP and the album it belongs to."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence, Set
from dataclasses import dataclass
from functools import lru_cache
from typing import TYPE_CHECKING

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.catalog import corrections, edition_filters
from app.catalog.identity import compare_recordings, recording
from app.catalog.models import CatalogAlbum, CatalogTrack
from app.identity.recordings import ROUNDING_S, SAME_RECORDING_S, Recording
from app.library import tracks
from app.library.artists import NOBODY_KNOWN, reader_of
from app.matching import versions
from app.matching.normalize import clean_isrc, effective_explicit, isrc_conflicts, same_version, to_latin, version_kind
from app.models.base import utcnow
from app.models.catalog import CatalogCache, CatalogRelease, CatalogReleaseRef, CatalogReleaseTrackLink
from app.models.library import Track, TrackApart

if TYPE_CHECKING:
    from app.library.artists import Reader

SHORT_RELEASES = {"single", "ep"}
SAME_REF_WEIGHT = 12
SAME_ISRC_WEIGHT = 10
SAME_DURATION_S = ROUNDING_S  # one recording in two catalogs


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


@lru_cache(maxsize=32768)
def _name_version_title(title: str) -> tuple[str, str | None]:
    text, label = versions.track_version(title)
    return (to_latin(text) or text), label


def _name_version(track: CatalogTrack) -> tuple[str, str | None]:
    """The track's script-folded name and the version it says (`versions.track_version`)."""
    return _name_version_title(track.title)


def _track_refs(track: CatalogTrack) -> tuple[str, ...]:
    refs: list[str] = []
    if track.ref:
        refs.append(track.ref)
    if track.verified_audio_ref:
        refs.append(track.verified_audio_ref)
    if track.spotify_id:
        refs.append(f"sp:{track.spotify_id}")
    return tuple(refs)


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
    return NOBODY_KNOWN


def _credited(album: CatalogAlbum, single: CatalogAlbum, people: Reader) -> bool:
    """The album's artist is one of the release's: its main one, or another it or its tracks credit — a catalog may
    list a joint single under the other artist («New Day» of WE and Daniel Shake, under Daniel Shake on Deezer).
    Who is who is the Hub's (`people`): one artist under every name and record of theirs."""
    ours = people.main(album)
    return bool(ours) and (ours in people.credited(single) or any(ours in people.credited(t) for t in single.tracks or []))


def _weight_with_recs(
    a: CatalogTrack,
    rec_a: Recording,
    b: CatalogTrack,
    rec_b: Recording,
    people: Reader,
) -> int:
    evidence = compare_recordings(rec_a, rec_b)
    if evidence.same_ref:
        return SAME_REF_WEIGHT
    title_a, label_a = _name_version(a)
    title_b, label_b = _name_version(b)
    if evidence.same_code and not ({"explicit", "artist_ref"} & set(evidence.conflicts)):
        vk_a, vk_b = version_kind(label_a), version_kind(label_b)
        if vk_a != vk_b and (vk_a is not None or vk_b is not None):
            return 0
        if "version" in evidence.conflicts and evidence.duration_delta is not None and evidence.duration_delta > 4:
            return 0
        if (
            not evidence.title_matches
            and title_a
            and title_b
            and title_a != title_b
            and evidence.duration_delta is not None
            and evidence.duration_delta > 4
        ):
            return 0
        return SAME_ISRC_WEIGHT
    if evidence.conflicts:
        return 0
    if not same_version(label_a, label_b) or bool(label_a) != bool(label_b):
        return 0
    if evidence.same_recording:
        return SAME_REF_WEIGHT if evidence.same_ref else SAME_ISRC_WEIGHT
    if evidence.same_code or evidence.duration_delta is None:
        return 0
    if title_a and title_a == title_b and (artists := rec_a.people or people.credited(a)):
        peers = rec_b.people or people.credited(b)
        # one catalog credits the track to its main artist alone, another to everyone on it (Deezer's «WE», Spotify's
        # «WE, Daniel Shake»): the one within the other
        if peers and (artists <= peers or peers <= artists):
            return 4 if evidence.duration_delta == 0 else 3
    return 0


def recording_weight(
    a: CatalogTrack,
    b: CatalogTrack,
    people: Reader | None = None,
    *,
    rec_cache: dict[int, Recording] | None = None,
) -> int:
    people = people or _nobody()
    if rec_cache is not None:
        rec_a = rec_cache.get(id(a))
        if rec_a is None:
            rec_a = rec_cache[id(a)] = recording(a, people=people)
        rec_b = rec_cache.get(id(b))
        if rec_b is None:
            rec_b = rec_cache[id(b)] = recording(b, people=people)
    else:
        rec_a, rec_b = recording(a, people=people), recording(b, people=people)
    return _weight_with_recs(a, rec_a, b, rec_b, people)


class AlbumIndex:
    """Pre-indexed non-bonus tracks of an album by `(ref, isrc, stem)` with cached `Recording`s for O(1) lookup."""

    __slots__ = ("album", "by_isrc", "by_orig_stem", "by_ref", "by_stem", "originals", "recs")

    def __init__(self, album: CatalogAlbum, people: Reader) -> None:
        self.album = album
        self.originals = [t for t in album.tracks or [] if not t.album_bonus]
        self.by_ref: dict[str, list[CatalogTrack]] = defaultdict(list)
        self.by_isrc: dict[str, list[CatalogTrack]] = defaultdict(list)
        self.by_stem: dict[str, list[CatalogTrack]] = defaultdict(list)
        self.by_orig_stem: dict[str, list[CatalogTrack]] = defaultdict(list)
        self.recs: dict[int, Recording] = {}
        for target in self.originals:
            self.recs[id(target)] = recording(target, people=people)
            for ref in _track_refs(target):
                self.by_ref[ref].append(target)
            if code := clean_isrc(target.isrc):
                self.by_isrc[code].append(target)
            stem, label = _name_version(target)
            if stem:
                self.by_stem[stem].append(target)
                if label is None:
                    self.by_orig_stem[stem].append(target)

    def candidates(self, track: CatalogTrack, stem: str) -> list[CatalogTrack]:
        found: dict[int, CatalogTrack] = {}
        for ref in _track_refs(track):
            for target in self.by_ref.get(ref, ()):
                found[id(target)] = target
        if code := clean_isrc(track.isrc):
            for target in self.by_isrc.get(code, ()):
                found[id(target)] = target
        if stem:
            for target in self.by_stem.get(stem, ()):
                found[id(target)] = target
        return list(found.values())


def matches(
    album: CatalogAlbum,
    single: CatalogAlbum,
    people: Reader | None = None,
    *,
    index: AlbumIndex | None = None,
    rec_cache: dict[int, Recording] | None = None,
) -> list[Match]:
    """The single's tracks on the album, each the album's recording or a version of its song. `people`: the Hub's
    `artists.Reader` of the two (`artists.reader_of`) — without it, names alone tell who is who."""
    people = people or _nobody()
    if album.record_type != "album" or single.record_type not in SHORT_RELEASES or not _credited(album, single, people):
        return []
    tracks = single.tracks or []
    if not tracks or (single.nb_tracks is not None and len(tracks) != single.nb_tracks):
        return []
    idx = index if index is not None else AlbumIndex(album, people)
    if not idx.originals:
        return []
    result = []
    for track in tracks:
        stem, label = _name_version(track)
        cand_targets = idx.candidates(track, stem)
        if cand_targets:
            if rec_cache is not None:
                rec_track = rec_cache.get(id(track))
                if rec_track is None:
                    rec_track = rec_cache[id(track)] = recording(track, people=people)
            else:
                rec_track = recording(track, people=people)
            same = [
                (weight, target)
                for target in cand_targets
                if (weight := _weight_with_recs(target, idx.recs[id(target)], track, rec_track, people))
            ]
        else:
            same = []
        top = max((weight for weight, _ in same), default=0)
        linked = [target for weight, target in same if weight == top]
        if len(linked) == 1:
            result.append(Match(track, linked[0], top))
            continue
        if len(linked) > 1 or not stem or not label:
            return []
        track_people = people.credited(track)
        versions_hit = [
            target for target in idx.by_orig_stem.get(stem, ())
            if (idx.recs[id(target)].people or people.credited(target)) & track_people
        ]
        if len(versions_hit) != 1:
            return []
        ours = people.main(album)
        same_primary = bool(ours) and (ours == people.main(single) or ours == people.main(track))
        if not same_primary:
            album_yr = edition_filters.album_effective_year(album)
            single_yr = single.release_date.year if single.release_date else single.year
            if album_yr and single_yr and (single_yr < album_yr - 1 or single_yr - album_yr >= 15):
                return []
        result.append(Match(track, versions_hit[0], 1, label))
    return result


async def match_editions(s: AsyncSession, album: CatalogAlbum, rows: list[CatalogRelease]) -> list[list[Match]]:
    if any(row.album_json is None for row in rows):
        return []

    singles = await corrections.albums(s, [edition_snapshot(row) for row in rows])
    people = await reader_of(s, [album, *singles])
    idx = AlbumIndex(album, people)
    pairs = [matches(album, single, people, index=idx) for single in singles]
    return pairs if all(pairs) else []


def _strong(pair: Match) -> bool:
    return pair.weight in (SAME_REF_WEIGHT, SAME_ISRC_WEIGHT)


def _proved(pair: Match) -> bool:
    """The single's track is the album's recording: the same reference or code; or the same name, the same artists
    and the same length (to 1 s on code-bearing catalogs, or 3 s when Yandex Music gives no codes)."""
    if _strong(pair):
        return True
    a, b = pair.track.duration_s, pair.album_track.duration_s
    if pair.weight < 3 or a is None or b is None:
        return False
    tol = SAME_RECORDING_S if ("ym" in (pair.track.source, pair.album_track.source)) else SAME_DURATION_S
    return abs(a - b) <= tol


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


def _valid_group_places(group: Sequence[Match]) -> bool:
    if not group:
        return False
    by_place: dict[tuple[str, str | None], list[Match]] = defaultdict(list)
    for pair in group:
        by_place[_place(pair)].append(pair)
    for (_, label), items in by_place.items():
        if len(items) == 1:
            continue
        if label is not None:
            return False
        exps = [effective_explicit(p.track.source, p.track.explicit, p.track.title) for p in items]
        codes = [clean_isrc(p.track.isrc) for p in items]
        if len(set(exps)) < len(items) and not (all(codes) and len(set(codes)) == 1):
            return False
    return True


def _missing_spotify_refs(groups: Sequence[Sequence[Match]], unknown: Set[str] = frozenset()) -> set[str] | None:
    """Of every catalog's copy of a release, matched to the album: the Spotify recordings whose codes are still
    wanted. Empty: every place is proved. None: some place cannot be proved."""
    if not groups or any(not _valid_group_places(group) for group in groups):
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


async def bound_tracks(s: AsyncSession, pairs: Sequence[Match]) -> dict[str, Track]:
    bound = await tracks.tracks_by_refs(s, [ref for p in pairs for ref in (p.track.ref, p.album_track.ref)])
    for ref in {ref for p in pairs for ref in (p.track.ref, p.album_track.ref) if ref.startswith("lib:")}:
        if track := await tracks.by_ref(s, ref):
            bound[ref] = track
    return bound


async def separated(s: AsyncSession, original: Track | None, version: Track | None) -> bool:
    if original is None or version is None or original.id == version.id:
        return False
    lo, hi = sorted((original.id, version.id))
    return await s.get(TrackApart, (lo, hi)) is not None


async def attachment_evidence(s: AsyncSession, album: CatalogAlbum, rows: Sequence[CatalogRelease],
                              groups: list[list[Match]]) -> AttachmentEvidence:
    ids = [row.id for row in rows]
    if not groups:
        return AttachmentEvidence()
    existing_links = await links(s, ids)
    if existing_links:
        album_refs = {t.ref for t in album.tracks or []}
        for rel_links in existing_links.values():
            if any(lk.album_track_ref not in album_refs for lk in rel_links.values()):
                return AttachmentEvidence()
    canonical = {row.album_json["ref"] for row in rows if row.album_json}
    snapshots = (await s.execute(select(CatalogReleaseRef.release_id, CatalogReleaseRef.album_json).where(
        CatalogReleaseRef.release_id.in_(ids), CatalogReleaseRef.album_json.is_not(None),
        CatalogReleaseRef.ref.not_in(canonical), ~CatalogReleaseRef.ref.startswith("lib:"),
    ))).all()
    told = [(ident, copy) for ident, snapshot in snapshots
            if (copy := CatalogAlbum.model_validate(snapshot)).tracks
            and (copy.nb_tracks is None or copy.nb_tracks == len(copy.tracks))]

    alternatives = await corrections.albums(s, (copy for _, copy in told))
    people = await reader_of(s, [album, *alternatives])
    idx = AlbumIndex(album, people)
    raw_alt_groups = [matches(album, alt, people, index=idx) for alt in alternatives]
    primary_groups = dict(zip(ids, groups, strict=True))
    positions = {ident: {pair.album_track.ref for pair in group} for ident, group in zip(ids, groups, strict=True)}
    primary_strong = {ident: all(_strong(pair) for pair in group) for ident, group in zip(ids, groups, strict=True)}
    alternative_groups: list[list[Match]] = []
    for (ident, alt), group in zip(told, raw_alt_groups, strict=True):
        if {pair.album_track.ref for pair in group} == positions[ident]:
            alternative_groups.append(group)
            continue
        prim = primary_groups.get(ident, [])
        alt_tracks = alt.tracks or ()
        if not group and len(alt_tracks) == len(prim) and all(
            not isrc_conflicts(at.isrc, pt.track.isrc)
            and (
                at.duration_s is None
                or pt.track.duration_s is None
                or abs(at.duration_s - pt.track.duration_s) <= 4
            )
            and (
                ((code_a := clean_isrc(at.isrc)) is not None and code_a == clean_isrc(pt.track.isrc))
                or _proved(pt)
                or pt.label is not None
                or primary_strong.get(ident, False)
            )
            for at, pt in zip(alt_tracks, prim, strict=True)
        ):
            continue
        return AttachmentEvidence()
    every = [*groups, *alternative_groups]
    missing = _missing_spotify_refs(every, await no_code(s, {
        ref for group in every for pair in group for ref in (pair.track.ref, pair.album_track.ref) if ref.startswith("sp:")}))
    if missing is None:
        return AttachmentEvidence()
    if missing:
        return AttachmentEvidence(missing_spotify_refs=frozenset(missing))
    pairs = [pair for group in [*groups, *alternative_groups] for pair in group]
    bound = await bound_tracks(s, pairs)
    for pair in pairs:  # a listener said two recordings: not the album's one (a version is another anyway)
        if pair.label is None and await separated(s, bound.get(pair.album_track.ref), bound.get(pair.track.ref)):
            return AttachmentEvidence()
    return AttachmentEvidence(confirmed=True)


def edition_snapshot(row: CatalogRelease) -> CatalogAlbum:
    return CatalogAlbum.model_validate(row.album_json)
