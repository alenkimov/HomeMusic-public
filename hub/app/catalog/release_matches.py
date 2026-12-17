"""Match releases across catalogs and keep their original names and tracklists."""

from __future__ import annotations

import asyncio
import logging
import math
from collections import defaultdict
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass
from datetime import date
from itertools import chain, combinations, product

from sqlalchemy import or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.catalog import registry, release_covers
from app.catalog.identity import recording_evidence
from app.catalog.merged_records import combined_track, readable
from app.catalog.models import CatalogAlbum, CatalogNotFound, CatalogTrack, SearchResults
from app.catalog.release_covers import same_cover_picture as _same_cover_picture
from app.errors import EXTERNAL_ERRORS
from app.identity.recordings import ROUNDING_S
from app.identity.tracklists import TOLERANCE
from app.library import album_names, artists, track_names
from app.library.tracks import bind_refs, tracks_by_refs
from app.matching import versions
from app.matching.normalize import (
    clean_edition_marker,
    clean_isrc,
    effective_explicit,
    isrc_conflicts,
    normalize_title,
    same_version,
    version_kind,
)
from app.models.catalog import CatalogRelease, CatalogReleaseMatch, CatalogReleaseRef
from app.models.library import Album

log = logging.getLogger(__name__)
COVER_TTL_S, pixels = release_covers.COVER_TTL_S, release_covers.pixels
same_picture, cover_of, kept_cover = release_covers.same_picture, release_covers.cover_of, release_covers.kept_cover
_ORDER = {"sp": 0, "am": 1, "ym": 2, "mb": 3, "dz": 4}
def _order(a: CatalogAlbum) -> tuple[int, str]:
    return _ORDER.get(a.source, len(_ORDER)), a.ref


# the days the catalogs may give one release: Deezer's often a few later
_CATALOG_DAYS = 7


def _upc(a: CatalogAlbum) -> str | None:
    value = (a.upc or "").strip()
    return (value.lstrip("0") or None) if value.isascii() and value.isdecimal() else None


def release_kind(a: CatalogAlbum) -> str:
    return "single" if a.record_type == "ep" else a.record_type


def same_kind(a: CatalogAlbum, b: CatalogAlbum) -> bool:
    """Whether two catalog copies are the same kind of release. Yandex Music knows no EP (`yandex_catalog`), so an EP
    on Spotify or Deezer appears as an album there."""
    if release_kind(a) == release_kind(b):
        return True
    return ((a.source == "ym" and a.record_type == "album" and b.record_type == "ep")
            or (b.source == "ym" and b.record_type == "album" and a.record_type == "ep"))


def track_count(a: CatalogAlbum) -> int | None:
    return a.nb_tracks or (len(a.tracks) if a.tracks else None)


def _titles_alike(left: str, right: str) -> bool:
    a, b = normalize_title(left), normalize_title(right)
    if not a.text or not b.text:
        return False
    if a.text == b.text or (bool(a.latin) and a.latin == b.latin):
        return True
    return a.text.replace(" ", "") == b.text.replace(" ", "") or (
        bool(a.latin) and a.latin.replace(" ", "") == b.latin.replace(" ", "")
    )


def _same_upc(a: CatalogAlbum, b: CatalogAlbum) -> bool:
    ua, ub = _upc(a), _upc(b)
    return bool(ua and ua == ub)


def _track_isrcs(a: CatalogAlbum) -> set[str]:
    return {code for t in (a.tracks or ()) if t.isrc and (code := clean_isrc(t.isrc))}


def _strong_isrc_match(a: CatalogAlbum, b: CatalogAlbum, *, require_all: bool = False) -> bool:
    """True when both releases have whole equal-length tracklists sharing >=80% (or 100%) of ISRCs."""
    na, nb = track_count(a), track_count(b)
    if not na or na != nb or not a.tracks or not b.tracks or len(a.tracks) != na or len(b.tracks) != nb:
        return False
    ia, ib = _track_isrcs(a), _track_isrcs(b)
    need = na if require_all else max(1, math.ceil(0.8 * na))
    return len(ia) >= need and len(ib) >= need and len(ia & ib) >= need


def _majority_isrc_match(a: CatalogAlbum, b: CatalogAlbum) -> bool:
    """True when multi-track releases (>=4 tracks) share >=60% of ISRCs (regional UPC / re-upload)."""
    na, nb = track_count(a), track_count(b)
    if not na or na < 4 or na != nb or not a.tracks or not b.tracks or len(a.tracks) != na or len(b.tracks) != nb:
        return False
    ia, ib = _track_isrcs(a), _track_isrcs(b)
    need = math.ceil(0.6 * na)
    return len(ia) >= need and len(ib) >= need and len(ia & ib) >= need


def _same_master_proof(a: CatalogAlbum, b: CatalogAlbum) -> bool:
    """Strong catalog identity (identical valid UPC or >=80% shared ISRCs) that overrides noisy metadata vetoes."""
    return _same_upc(a, b) or _strong_isrc_match(a, b)


# One release in two catalogs is one, or not: nobody is asked. What decides is a list of rules, read in order — first
# what rules a match out (`_veto`), then what makes it one (`same_release`); the verdict names the rule that decided,
# in the listener's words (the journal, `scripts/diag.py releases-compare`).


@dataclass(frozen=True, slots=True)
class Verdict:
    one: bool
    rule: str  # what decided: a veto («count») or a rule of one release («barcode»); «none» — nothing did
    why: str


def _dates_told(a: CatalogAlbum, b: CatalogAlbum, people: artists.Reader | None) -> bool:
    """The days the two give may be one release's: near enough between catalogs, or not believed at all where they
    hold the same recordings (a reissue dated by its new day)."""
    return _catalog_dates(a, b) or _same_content(a, b, people)


def _release_version(title: str) -> str | None:
    """Real recording version of a release title (`remix`, `live`, `acoustic`, `radio edit`, named version),
    ignoring benign catalog notes like `(OST «...»)` or `(From the Film ...)`."""
    return versions.track_version(versions.release_title(title))[1]


def _veto(a: CatalogAlbum, b: CatalogAlbum, people: artists.Reader | None = None) -> Verdict | None:
    """What rules out that the two are one release, the first of it: what they say of themselves, then their
    tracklists where both are given whole."""
    def no(rule: str, why: str) -> Verdict:
        return Verdict(False, rule, why)

    if track_count(a) and track_count(b) and track_count(a) != track_count(b):
        return no("count", "Разное число треков")
    same_upc = _same_upc(a, b)
    strong_isrc = _strong_isrc_match(a, b)
    all_isrc = _strong_isrc_match(a, b, require_all=True)
    majority_isrc = strong_isrc or _majority_isrc_match(a, b)
    exp_a = effective_explicit(a.source, a.explicit, a.title)
    exp_b = effective_explicit(b.source, b.explicit, b.title)
    title_clean = clean_edition_marker(a.title) is False or clean_edition_marker(b.title) is False
    # Identical UPC or 100% shared ISRCs proves the exact same master even when one catalog omitted/flipped explicit
    # (unless one title explicitly declares itself a Clean/Edited edition).
    if exp_a is not None and exp_b is not None and exp_a != exp_b and (title_clean or not (same_upc or all_isrc)):
        return no("explicit", "Один с цензурой, другой без")
    if not (same_upc or strong_isrc):
        if not same_kind(a, b):
            return no("kind", "Разный вид релиза")
        if _upc(a) and _upc(b) and _upc(a) != _upc(b) and not majority_isrc:
            return no("upc", "Разные штрихкоды")
        dated = _dates_told(a, b, people)
        if a.release_date and b.release_date and a.release_date != b.release_date and not dated:
            return no("day", "Вышли в разные дни")
        year_a = a.release_date.year if a.release_date else a.year
        year_b = b.release_date.year if b.release_date else b.year
        if year_a and year_b and year_a != year_b and not dated:
            return no("year", "Вышли в разные годы")
        if (versions.edition_marks(a.title) != versions.edition_marks(b.title)
                or not same_version(_release_version(a.title), _release_version(b.title))):
            return no("edition", "Разные издания")
    if a.tracks and b.tracks and len(a.tracks) == track_count(a) and len(b.tracks) == track_count(b):
        return _tracklist_veto(a, b, people)
    return None


def _aligned_pairs(left: list[CatalogTrack], right: list[CatalogTrack], *, by_isrc: bool) -> list[tuple[CatalogTrack, CatalogTrack]]:
    if by_isrc:
        right_by_code = {code: t for t in right if t.isrc and (code := clean_isrc(t.isrc))}
        if len(right_by_code) == len(right):
            mapped = [right_by_code.get(clean_isrc(x.isrc) or "") for x in left]
            if all(m is not None for m in mapped):
                return [(x, m) for x, m in zip(left, mapped, strict=True) if m is not None]
    return list(zip(left, right, strict=True))


def _tracklist_veto(a: CatalogAlbum, b: CatalogAlbum, people: artists.Reader | None = None) -> Verdict | None:
    """The two tracklists, both whole: every track paired with one of the other in order — by its recording code,
    else by its length (`identity.tracklists`) — or what parts them."""
    left, right = _ordered(a), _ordered(b)
    if (not left or len(left) != track_count(a) or len(right) != track_count(b)
            or len({t.ref for t in left}) != len(left) or len({t.ref for t in right}) != len(right)):
        return Verdict(False, "tracks", "Трек-лист неполный")
    if len(left) != len(right):
        return Verdict(False, "tracks", "Трек-листы расходятся")
    all_isrc = _strong_isrc_match(a, b, require_all=True)
    strong_isrc = all_isrc or _strong_isrc_match(a, b)
    majority_isrc = strong_isrc or _majority_isrc_match(a, b)
    same_upc = _same_upc(a, b)
    # both catalogs say the same of the whole release («explicit»): one marking a track of it so and the other not is
    # their own way of marking (Deezer and Yandex part on «Любовь и Ракеты, Ч.1»), not a clean cut of the release
    exp_a = effective_explicit(a.source, a.explicit, a.title)
    exp_b = effective_explicit(b.source, b.explicit, b.title)
    noise = {"explicit"} if (same_upc or (exp_a is not None and exp_a == exp_b)) else set()
    for x, y in _aligned_pairs(left, right, by_isrc=all_isrc):
        pair = recording_evidence(x, y, tolerance=TOLERANCE, people=people or artists.NOBODY_KNOWN)
        conflicts = set(pair.conflicts) - noise
        if "explicit" in conflicts:
            tx = effective_explicit(a.source, x.explicit, x.title)
            ty = effective_explicit(b.source, y.explicit, y.title)
            if tx is None or ty is None or tx == ty or pair.same_code:
                conflicts.discard("explicit")
        if pair.same_code:
            # Identical ISRC is the same master recording; ignore catalog version/duration/artist_ref noise.
            conflicts.discard("version")
            conflicts.discard("artist_ref")
            conflicts.discard("duration")
        elif (same_upc or strong_isrc) and (
            _titles_alike(x.title, y.title) or (pair.duration_delta is not None and pair.duration_delta <= 4)
        ):
            # Identical UPC or >=80% shared ISRCs proves the same release even if one catalog mistyped an ISRC or label.
            conflicts.discard("isrc")
            conflicts.discard("version")
            conflicts.discard("artist_ref")
            if pair.duration_delta is not None and pair.duration_delta <= 4:
                conflicts.discard("duration")
        elif majority_isrc and _titles_alike(x.title, y.title) and pair.duration_delta is not None and pair.duration_delta <= TOLERANCE:
            conflicts.discard("isrc")
            conflicts.discard("version")
            conflicts.discard("artist_ref")
        if "version" in conflicts and pair.duration_delta is not None and pair.duration_delta <= TOLERANCE:
            vx = version_kind(normalize_title(x.title).version)
            vy = version_kind(normalize_title(y.title).version)
            if vx == vy == "live":
                conflicts.discard("version")
        if conflicts or (pair.duration_delta is None and not pair.same_recording and not pair.same_code):
            return Verdict(False, "tracks", f"Трек-листы расходятся: «{x.title}» и «{y.title}»")
    return None


def _all_codes(a: CatalogAlbum, b: CatalogAlbum, people: artists.Reader | None) -> bool:
    """Every track of the one has the recording code of its pair in the other, of the same artist."""
    pairs = list(zip(_ordered(a), _ordered(b), strict=False))
    return bool(pairs) and all(
        (e := recording_evidence(x, y, tolerance=TOLERANCE, people=people or artists.NOBODY_KNOWN)).same_code
        and e.artist_similarity == 1 for x, y in pairs)


def compatible(a: CatalogAlbum, b: CatalogAlbum, *, linked_profiles: bool = False,
               people: artists.Reader | None = None) -> bool:
    """Nothing rules out that the two are one release (`_veto`)."""
    if a.source == b.source and not linked_profiles:
        return False
    return _veto(a, b, people) is None


def _same_artist(a: CatalogAlbum, b: CatalogAlbum, people: artists.Reader) -> bool:
    """Whose the two are: one artist here among those they credit (`Reader.who`) — a joint single listed under the
    other artist by one catalog («K-POP» of Travis Scott on Spotify, of The Weeknd on Deezer) is theirs alike."""
    return bool(people.credited(a) & people.credited(b))


def _ordered(a: CatalogAlbum) -> list[CatalogTrack]:
    rows = list(a.tracks or [])
    if all(t.track_no for t in rows):
        rows.sort(key=lambda t: (t.disc_no or 1, t.track_no))
    return rows


def _catalog_dates(a: CatalogAlbum, b: CatalogAlbum) -> bool:
    """The days two catalogs give may be one release's: a week apart (Deezer/regional releases often drift a few days),
    or one of them only a year (January 1st)."""
    left, right = a.release_date, b.release_date
    if not left or not right:
        return False
    apart = abs((left - right).days)
    return apart <= _CATALOG_DAYS or (left.year == right.year and any(day.month == day.day == 1 for day in (left, right)))


def _same_content(a: CatalogAlbum, b: CatalogAlbum, people: artists.Reader | None) -> bool:
    """The two hold the same recordings: >=80% shared ISRCs — or, of three tracks and more, every track
    named the same (including Latin transliteration) and as long to a second."""
    if _strong_isrc_match(a, b):
        return True
    pairs = list(zip(_ordered(a), _ordered(b), strict=False))
    if not pairs or len(pairs) != track_count(a) or track_count(a) != track_count(b):
        return False
    return len(pairs) >= 3 and all(
        _titles_alike(x.title, y.title) and x.duration_s and y.duration_s
        and abs(x.duration_s - y.duration_s) <= ROUNDING_S for x, y in pairs)


def _raw_explicit_conflict(a_exp: bool | None, b_exp: bool | None) -> bool:
    return (a_exp is True and b_exp is False) or (b_exp is True and a_exp is False)


def _regional_reupload_tracks_match(a: CatalogAlbum, b: CatalogAlbum, *, max_dur_delta: int = TOLERANCE) -> bool:
    """True when two multi-track copies have whole identical tracklists (titles, versions, durations <= tolerance)
    with matching kind, non-remaster edition marks, and zero raw/effective explicit disagreement."""
    na, nb = track_count(a), track_count(b)
    if not na or na < 2 or na != nb or not same_kind(a, b):
        return False
    left, right = _ordered(a), _ordered(b)
    if len(left) != na or len(right) != nb or len({t.ref for t in left}) != na or len({t.ref for t in right}) != nb:
        return False
    if ((versions.edition_marks(a.title) - {"remaster"}) != (versions.edition_marks(b.title) - {"remaster"})
            or not same_version(_release_version(a.title), _release_version(b.title))):
        return False
    exp_a = effective_explicit(a.source, a.explicit, a.title)
    exp_b = effective_explicit(b.source, b.explicit, b.title)
    if _raw_explicit_conflict(a.explicit, b.explicit) or (exp_a is not None and exp_b is not None and exp_a != exp_b):
        return False
    both_explicit = exp_a is True and exp_b is True
    for x, y in zip(left, right, strict=True):
        if not both_explicit:
            if _raw_explicit_conflict(x.explicit, y.explicit):
                return False
            tx = effective_explicit(a.source, x.explicit, x.title)
            ty = effective_explicit(b.source, y.explicit, y.title)
            if tx is not None and ty is not None and tx != ty:
                return False
        if not _titles_alike(x.title, y.title):
            return False
        if not same_version(normalize_title(x.title).version, normalize_title(y.title).version):
            return False
        if not (x.duration_s and y.duration_s and abs(x.duration_s - y.duration_s) <= max_dur_delta):
            return False
    return True


async def same_release(
    a: CatalogAlbum, b: CatalogAlbum, cover: Callable[[CatalogAlbum], Awaitable[bytes | None]],
    people: artists.Reader | None = None,
    *, allow_trackless: bool = False,
) -> Verdict:
    """Whether the two copies are one release, and by which rule — the first that holds, after the vetoes
    (`_veto`): one barcode; >=80% shared ISRCs; else, the tracks named alike (script-folded) or the day near, one
    cover (as an address, as a picture: two pictures apart rule it out), a file heard as the other's track, the
    same recordings (dates not believed), the same names and lengths at near days."""
    if veto := _veto(a, b, people):
        if (
            veto.rule in ("upc", "edition", "tracks")
            and _catalog_dates(a, b)
            and _regional_reupload_tracks_match(a, b)
            and await _same_cover_picture(a, b, cover) is True
        ):
            return Verdict(True, "cover", "Та же обложка")
        return veto
    whole_a = bool(a.tracks) and len(a.tracks) == track_count(a)
    whole_b = bool(b.tracks) and len(b.tracks) == track_count(b)
    if not (whole_a and whole_b):
        if not allow_trackless:
            return _tracklist_veto(a, b, people) or Verdict(False, "tracks", "Трек-лист неполный")
        # Offline trackless proof: identical valid barcode (same master), or identical cover + same/near date + same count & title.
        if _same_upc(a, b):
            return Verdict(True, "barcode", "Один штрихкод")
        if track_count(a) and track_count(a) == track_count(b):
            same_day = a.release_date is not None and a.release_date == b.release_date
            near_day = same_day or _catalog_dates(a, b)
            same_rel_title = _titles_alike(versions.release_title(a.title), versions.release_title(b.title))
            if near_day and (same_rel_title or same_day):
                if (a.cover_small_url and a.cover_small_url == b.cover_small_url) or (a.cover_url and a.cover_url == b.cover_url):
                    return Verdict(True, "cover", "Та же обложка")
                left_cover, right_cover = await asyncio.gather(cover(a), cover(b))
                if left_cover and right_cover:
                    if same_picture(left_cover, right_cover):
                        return Verdict(True, "cover", "Та же обложка")
                    return Verdict(False, "cover", "Разные обложки")
        return Verdict(False, "tracks", "Трек-лист неполный")
    if veto := _tracklist_veto(a, b, people):
        return veto
    if _same_upc(a, b):
        return Verdict(True, "barcode", "Один штрихкод")
    if _strong_isrc_match(a, b):
        return Verdict(True, "codes", "У всех треков те же коды записи")
    same_day = a.release_date is not None and a.release_date == b.release_date
    near_day = same_day or _catalog_dates(a, b)
    pairs = list(zip(_ordered(a), _ordered(b), strict=True))
    same_titles = all(_titles_alike(x.title, y.title) for x, y in pairs)
    if not same_titles and not near_day:
        return Verdict(False, "none", "Треки названы иначе, и вышли в разные дни")
    durs_rounding = all(x.duration_s and y.duration_s and abs(x.duration_s - y.duration_s) <= ROUNDING_S for x, y in pairs)
    same_rel_title = _titles_alike(versions.release_title(a.title), versions.release_title(b.title))
    # Multi-track re-uploads with identical title, date, and every track name + duration to 1s
    # are unmistakably the same release even when a new distributor replaced the cover artwork.
    if len(pairs) >= 3 and same_titles and durs_rounding and same_rel_title and near_day:
        return Verdict(True, "tracklist", "Те же названия и длины треков, близкие даты")
    if (a.cover_small_url and a.cover_small_url == b.cover_small_url) or (a.cover_url and a.cover_url == b.cover_url):
        return Verdict(True, "cover", "Та же обложка")
    left_cover, right_cover = await asyncio.gather(cover(a), cover(b))
    if left_cover and right_cover:
        if same_picture(left_cover, right_cover):
            return Verdict(True, "cover", "Та же обложка")
        return Verdict(False, "cover", "Разные обложки")
    if same_titles and any(x.verified_audio_ref == y.ref or y.verified_audio_ref == x.ref for x, y in pairs):
        return Verdict(True, "heard", "Файл одного услышан как трек другого")
    if not near_day or any(d and d.month == d.day == 1 for d in (a.release_date, b.release_date)):
        if same_titles and _same_content(a, b, people):
            return Verdict(True, "recordings", "Те же записи; даты каталогов не в счёт")
        return Verdict(False, "none", "Даты далеко друг от друга, а записи не те же")
    if same_titles and durs_rounding:
        return Verdict(True, "tracklist", "Те же названия и длины треков, близкие даты")
    if len(pairs) >= 3 and same_day and durs_rounding and same_rel_title:
        return Verdict(True, "tracklist", "Та же дата, название релиза и длины всех треков")
    return Verdict(False, "none", "Ни одно правило не подошло")


TRACKLIST_FETCHES = 12  # tracklists asked of the catalogs in one look at an artist's copies, at most


async def groups_for(s: AsyncSession, refs: Iterable[str]) -> dict[str, list[CatalogAlbum]]:
    want = list(set(refs))
    if not want:
        return {}
    tr = CatalogReleaseMatch
    ids = select(tr.group_ref).where(tr.ref.in_(want))
    by_group: dict[str, list[CatalogAlbum]] = defaultdict(list)
    for row in (await s.scalars(select(tr).where(tr.group_ref.in_(ids)))).all():
        by_group[row.group_ref].append(CatalogAlbum.model_validate(row.album_json))
    groups = [sorted(group, key=_order) for group in by_group.values()]
    return {album.ref: group for group in groups for album in group}


def combined(group: list[CatalogAlbum]) -> CatalogAlbum:
    """The representative card, carrying the other catalog names at the same track positions."""
    ordered_group = sorted(group, key=_order)
    head, *rest = ordered_group
    paired = track_groups(ordered_group)
    by_ref = {tr.ref: rows for rows in paired for tr in rows}
    title, others = readable(head.title, [*head.alternate_titles, *(a.title for a in rest)])
    explicit: bool | None = (
        True if any(a.explicit is True for a in group)
        else False if any(effective_explicit(a.source, a.explicit, a.title) is False for a in group)
        else head.explicit
    )
    upc = head.upc or next((a.upc for a in rest if a.upc), None)
    track_source = next((a for a in ordered_group if a.tracks), head)
    tracks = (
        [combined_track(by_ref[t.ref]) for t in track_source.tracks if t.ref in by_ref]
        if track_source.tracks and paired else track_source.tracks
    )
    return head.model_copy(update={
        "title": title,
        "alternate_titles": others,
        "explicit": explicit,
        "upc": upc,
        "tracks": tracks,
        "nb_tracks": head.nb_tracks or track_source.nb_tracks,
    })


def track_groups(group: list[CatalogAlbum]) -> list[list[CatalogTrack]]:
    with_tracks = [
        _ordered(a) for a in sorted(group, key=_order)
        if a.tracks and (not track_count(a) or len(a.tracks) == track_count(a))
    ]
    if not with_tracks:
        return []
    expected = len(with_tracks[0])
    aligned = [rows for rows in with_tracks if len(rows) == expected]
    return [list(tracks) for tracks in zip(*aligned, strict=True)]


def track_versions(group: list[CatalogAlbum], ref: str | None) -> list[CatalogTrack]:
    return next((rows for rows in track_groups(group) if any(t.ref == ref for t in rows)), [])


def _album_snapshot(album: CatalogAlbum) -> dict:
    snapshot = album.model_dump(mode="json")
    for track in snapshot["tracks"] or []:
        track.pop("spotify_plays", None)  # Counts keep their own expiry via the track audience API.
    return snapshot


async def _copy_names(s: AsyncSession, group: list[CatalogAlbum]) -> None:
    variants = track_groups(group)
    refs = {a.ref for a in group}
    known = await tracks_by_refs(s, (t.ref for rows in variants for t in rows))
    local = {ref: t for ref, t in known.items() if (t.catalog or {}).get("album_ref") in refs | {None}}
    albums = {t.album_id for t in local.values() if t.album_id}
    deezer = [a.id for a in group if a.source == "dz"]
    for album in (await s.scalars(select(Album).where(or_(Album.id.in_(albums), Album.deezer_album_id.in_(deezer))))).all():
        for item in group:
            await album_names.add(s, album, item.title, "catalog")
    for rows in variants:
        linked = {local[t.ref].id: local[t.ref] for t in rows if t.ref in local}
        if len(linked) == 1:
            await bind_refs(s, next(iter(linked.values())), (t.ref for t in rows))
        for track in linked.values():
            for item in rows:
                await track_names.add_title(s, track, item.title, "catalog")


def _bridge_peer_conflict(x: CatalogAlbum, y: CatalogAlbum, *, same_master: bool) -> bool:
    """Check whether transitive peers `(x, y)` from two already-consistent groups have a genuine structural conflict."""
    nx, ny = track_count(x), track_count(y)
    if nx and ny and nx != ny:
        return True
    clean_x, clean_y = clean_edition_marker(x.title) is False, clean_edition_marker(y.title) is False
    if (clean_x and y.explicit is True) or (clean_y and x.explicit is True):
        return True
    same_upc = _same_upc(x, y)
    all_isrc = _strong_isrc_match(x, y, require_all=True)
    exp_x, exp_y = effective_explicit(x.source, x.explicit, x.title), effective_explicit(y.source, y.explicit, y.title)
    if exp_x is not None and exp_y is not None and exp_x != exp_y and (clean_x or clean_y or not (same_upc or all_isrc)):
        return True
    if same_upc or all_isrc or (_strong_isrc_match(x, y) and not _raw_explicit_conflict(x.explicit, y.explicit)):
        return False
    if not same_master and not same_kind(x, y):
        return True
    if not same_master and (
        (versions.edition_marks(x.title) - {"remaster"}) != (versions.edition_marks(y.title) - {"remaster"})
        or not same_version(_release_version(x.title), _release_version(y.title))
    ):
        return True
    whole_x = bool(x.tracks and nx and len(x.tracks) == nx)
    whole_y = bool(y.tracks and ny and len(y.tracks) == ny)
    if _raw_explicit_conflict(x.explicit, y.explicit) and (
        (_upc(x) and _upc(y) and _upc(x) != _upc(y)) or not (whole_x and whole_y)
    ):
        return True
    if whole_x and whole_y:
        lx, ly = _ordered(x), _ordered(y)
        if any(isrc_conflicts(tx.isrc, ty.isrc) for tx, ty in zip(lx, ly, strict=True)):
            if not _regional_reupload_tracks_match(x, y, max_dur_delta=5):
                return True
        if not same_master and not _majority_isrc_match(x, y):
            for tx, ty in zip(lx, ly, strict=True):
                if tx.duration_s and ty.duration_s and abs(tx.duration_s - ty.duration_s) > 5:
                    return True
                if not same_version(normalize_title(tx.title).version, normalize_title(ty.title).version):
                    return True
    return False


def _bridge_conflict(
    left: list[CatalogAlbum], right: list[CatalogAlbum], verified: set[frozenset[str]], *, same_master: bool,
) -> bool:
    return any(
        frozenset((x.ref, y.ref)) not in verified and _bridge_peer_conflict(x, y, same_master=same_master)
        for x in left for y in right
    )


async def save_pairs(
    s: AsyncSession,
    pairs: list[tuple[CatalogAlbum, CatalogAlbum]],
    *,
    people: artists.Reader | None = None,
) -> bool:
    if not pairs:
        return False
    await registry.lock_editions(s)
    saved = await groups_for(s, (a.ref for pair in pairs for a in pair))
    all_refs = {a.ref for pair in pairs for a in pair} | {a.ref for g in saved.values() for a in g}
    root_by_ref, _ = await registry.addresses(s, all_refs)
    root_ids = set(root_by_ref.values())
    alb_by_root = (
        dict((await s.execute(select(CatalogRelease.id, CatalogRelease.album_id).where(
            CatalogRelease.id.in_(root_ids), CatalogRelease.album_id.is_not(None),
        ))).all()) if root_ids else {}
    )
    verified = {frozenset((a.ref, b.ref)) for a, b in pairs}
    changed: dict[str, list[CatalogAlbum]] = {}
    for a, b in pairs:
        left, right = saved.get(a.ref, [a]), saved.get(b.ref, [b])
        refs_a, refs_b = {x.ref for x in left}, {x.ref for x in right}
        if refs_a & refs_b:
            continue
        albs = {alb_by_root[root_by_ref[r]] for r in (refs_a | refs_b) if r in root_by_ref and root_by_ref[r] in alb_by_root}
        if len(albs) > 1 or _bridge_conflict(left, right, verified, same_master=_same_master_proof(a, b)):
            continue
        group = sorted([*left, *right], key=_order)
        changed.pop(left[0].ref, None)
        changed.pop(right[0].ref, None)
        changed[group[0].ref] = group
        saved.update((item.ref, group) for item in group)
    if not changed:
        return False
    for ref, group in changed.items():
        decorated = {a.ref for a in group if a.corrections or any(t.corrections for t in a.tracks or [])}
        if decorated:
            snapshots = dict((await s.execute(select(CatalogReleaseRef.ref, CatalogReleaseRef.album_json).where(
                CatalogReleaseRef.ref.in_(decorated), CatalogReleaseRef.album_json.is_not(None),
            ))).all())
            group = [CatalogAlbum.model_validate(snapshots[a.ref]) if a.ref in snapshots else a for a in group]
        stmt = insert(CatalogReleaseMatch)
        await s.execute(stmt.on_conflict_do_update(
            index_elements=[CatalogReleaseMatch.ref],
            set_={name: getattr(stmt.excluded, name) for name in ("group_ref", "album_json", "search_key")},
        ), [{
            "ref": a.ref, "group_ref": ref, "album_json": _album_snapshot(a),
            "search_key": artists.fold(" ".join([a.title, a.artist, *(t.title for t in a.tracks or [])])),
        } for a in group])
        await _copy_names(s, group)
        await registry.remember(s, combined(group), [a.ref for a in group], create=False)
    await s.commit()
    return True


@dataclass(frozen=True, slots=True)
class _AlbumKey:
    album: CatalogAlbum
    ref: str
    source: str
    kind: str
    record_type: str
    n_tracks: int | None
    upc: str | None
    release_date: date | None
    year: int | None
    has_time: bool
    explicit: bool | None
    folded_title: str
    edition_marks: frozenset[str]
    release_version: str | None
    credited: frozenset[str]
    saved_peers: frozenset[str]
    has_full_tracks: bool


def _album_key(a: CatalogAlbum, saved: dict[str, list[CatalogAlbum]], people: artists.Reader) -> _AlbumKey:
    n_tracks = track_count(a)
    year = a.release_date.year if a.release_date else a.year
    return _AlbumKey(
        album=a,
        ref=a.ref,
        source=a.source,
        kind=release_kind(a),
        record_type=a.record_type,
        n_tracks=n_tracks,
        upc=_upc(a),
        release_date=a.release_date,
        year=year,
        has_time=bool(a.year or a.release_date),
        explicit=effective_explicit(a.source, a.explicit, a.title),
        folded_title=artists.fold(a.title),
        edition_marks=versions.edition_marks(a.title),
        release_version=_release_version(a.title),
        credited=frozenset(people.credited(a)),
        saved_peers=frozenset(p.ref for p in saved.get(a.ref, ())),
        has_full_tracks=bool(a.tracks and len(a.tracks) == n_tracks),
    )


def _pair_priority(a: _AlbumKey, b: _AlbumKey) -> int:
    if a.upc and a.upc == b.upc:
        return 0
    if a.release_date and a.release_date == b.release_date:
        return 1 if a.folded_title != b.folded_title else 2
    if a.has_time and b.has_time:
        return 3
    return 4


def _pick_candidate_pairs(
    candidates: list[CatalogAlbum],
    saved: dict[str, list[CatalogAlbum]],
    people: artists.Reader,
    affected: set[str] | None,
) -> list[tuple[CatalogAlbum, CatalogAlbum]]:
    """Precompute per-album comparison keys and select the top 24 compatible pairs (runs off the event loop)."""
    keys = [_album_key(a, saved, people) for a in candidates]
    comparisons: Iterable[tuple[_AlbumKey, _AlbumKey]] = combinations(keys, 2)
    if affected is not None:
        expanded = affected | {a.ref for ref in affected for a in saved.get(ref, [])}
        touched = [k for k in keys if k.ref in expanded]
        untouched = [k for k in keys if k.ref not in expanded]
        comparisons = chain(combinations(touched, 2), product(touched, untouched))

    ranked: list[tuple[int, CatalogAlbum, CatalogAlbum]] = []
    for a, b in comparisons:
        if b.ref in a.saved_peers:
            continue
        if a.source == b.source and not (a.upc and a.upc == b.upc) and a.folded_title != b.folded_title:
            continue
        if a.credited.isdisjoint(b.credited):
            continue
        prio = _pair_priority(a, b)
        if prio >= 4:
            continue
        if (v := _veto(a.album, b.album, people)) is not None and not (
            v.rule in ("upc", "edition", "tracks") and a.has_full_tracks and b.has_full_tracks
            and _catalog_dates(a.album, b.album) and _regional_reupload_tracks_match(a.album, b.album)
        ):
            continue
        ranked.append((prio, a.album, b.album))
    ranked.sort(key=lambda item: item[0])
    # Pairs that already have tracklists or identical UPC don't need network fetches; keep the 24-pair cap only on fetches.
    ready = [(a, b) for _, a, b in ranked if (a.tracks and b.tracks) or _same_upc(a, b)]
    need_fetch = [(a, b) for _, a, b in ranked if not ((a.tracks and b.tracks) or _same_upc(a, b))][:24]
    return [*ready, *need_fetch]


async def discover(
    s: AsyncSession, albums: Iterable[CatalogAlbum], fetch: Callable[[CatalogAlbum], Awaitable[CatalogAlbum]],
    *, affected: set[str] | None = None,
) -> dict[str, list[CatalogAlbum]]:
    albums = list({a.ref: a for a in albums if a.source in _ORDER}.values())
    saved = await groups_for(s, (a.ref for a in albums))
    known = {a.ref: a for group in saved.values() for a in group}
    fresh = {a.ref: a for a in albums}
    candidates = list(({**fresh, **known} if affected is None else {**known, **fresh}).values())
    people = await artists.reader_of(s, candidates)
    # Keep catalog lookups bounded and off the asyncio loop: prolific artists across 4 catalogs have O(N²) pairs.
    pairs = await asyncio.to_thread(_pick_candidate_pairs, candidates, saved, people, affected)
    if not pairs:
        return saved
    gate = asyncio.Semaphore(6)
    details: dict[str, asyncio.Task[CatalogAlbum | None]] = {}
    covers: dict[str, asyncio.Task[bytes | None]] = {}

    async def full(a: CatalogAlbum) -> CatalogAlbum | None:
        try:
            async with gate:
                return a if a.tracks else await fetch(a)
        except (CatalogNotFound, *EXTERNAL_ERRORS, TypeError, ValueError, KeyError) as error:
            log.info("Release %s unavailable for comparison: %r", a.ref, error)
            return None

    async def cover(a: CatalogAlbum) -> bytes | None:
        try:
            async with gate:
                return await cover_of(a)
        except (OSError, ValueError) as error:
            log.info("Release %s cover unavailable for comparison: %r", a.ref, error)
            return None

    async def check(a: CatalogAlbum, b: CatalogAlbum) -> tuple[CatalogAlbum, CatalogAlbum] | None:
        try:
            left, right = await asyncio.gather(details[a.ref], details[b.ref])
            if left and right and _same_artist(left, right, people):
                verdict = await same_release(left, right, picture, people)
                if verdict.one:
                    log.info("releases %s and %s are one: %s", left.ref, right.ref, verdict.why)
                    return left, right
        except (CatalogNotFound, *EXTERNAL_ERRORS, TypeError, ValueError, KeyError) as error:
            log.info("Could not compare releases %s and %s: %r", a.ref, b.ref, error)
        return None

    async def picture(a: CatalogAlbum) -> bytes | None:
        if a.ref not in covers:
            covers[a.ref] = group.create_task(cover(a))
        return await covers[a.ref]

    try:
        async with asyncio.timeout(9), asyncio.TaskGroup() as group:
            for a, b in pairs:
                for album in (a, b):
                    if album.ref not in details:
                        details[album.ref] = group.create_task(full(album))
            checks = [group.create_task(check(a, b)) for a, b in pairs]
    except TimeoutError:
        log.debug("release_matches: release detail checks timed out for %d pairs", len(pairs))
    except ExceptionGroup as error:
        log.info("Release details unavailable: %s", error)
    matches = [result for task in checks if task.done() and not task.cancelled() and task.exception() is None
               if (result := task.result()) is not None]
    if not matches:
        return saved
    # Equal confidence for two records in the same catalog is ambiguous.
    alternatives: dict[tuple[str, str], list[str]] = defaultdict(list)
    for a, b in matches:
        alternatives[a.ref, b.source].append(b.ref)
        alternatives[b.ref, a.source].append(a.ref)
    await save_pairs(s, [(a, b) for a, b in matches
                     if len(alternatives[a.ref, b.source]) == len(alternatives[b.ref, a.source]) == 1], people=people)
    return await groups_for(s, (a.ref for a in albums))


async def search(s: AsyncSession, query: str) -> SearchResults:
    words = artists.fold(query).split()
    if not words:
        return SearchResults()
    candidates = (await s.scalars(select(CatalogReleaseMatch).where(*(
        CatalogReleaseMatch.search_key.contains(word, autoescape=True) for word in words
    )).order_by(CatalogReleaseMatch.ref).limit(100))).all()
    results = SearchResults()
    for row in candidates:
        album = CatalogAlbum.model_validate(row.album_json)
        if all(w in artists.fold(f"{album.artist} {album.title}") for w in words):
            results.albums.append(album)
        results.tracks.extend(t for t in album.tracks or []
                              if all(w in artists.fold(f"{t.artist} {t.title} {album.title}") for w in words))
    return results
