"""Match releases across catalogs and keep their original names and tracklists."""

from __future__ import annotations

import asyncio
import io
import logging
from collections import defaultdict
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass
from datetime import date
from itertools import chain, combinations, product

from PIL import Image, ImageOps
from sqlalchemy import or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.catalog import registry
from app.catalog.cache import cache_get, cache_set
from app.catalog.identity import recording_evidence
from app.catalog.merged_records import combined_track, readable
from app.catalog.models import CatalogAlbum, CatalogNotFound, CatalogTrack, SearchResults
from app.covers import allowed, fetch_cover, kept_path
from app.errors import EXTERNAL_ERRORS
from app.identity.recordings import ROUNDING_S
from app.identity.tracklists import TOLERANCE
from app.library import album_names, artists, track_names
from app.library.tracks import bind_refs, tracks_by_refs
from app.matching import versions
from app.matching.normalize import explicit_marker, normalize_title, same_version
from app.models.catalog import CatalogReleaseMatch, CatalogReleaseRef
from app.models.library import Album

log = logging.getLogger(__name__)
_ORDER = {"sp": 0, "am": 1, "dz": 2, "ym": 3}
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


def effective_explicit(source: str, explicit: bool | None, title: str = "") -> bool | None:
    """Distinguish a confirmed Clean edition (`False`) from an untagged boolean (`None`).
    Deezer (`explicit_lyrics`) and Spotify (`NONE`) emit `False` whenever a release/track has no explicit tag,
    not only for censored/clean editions; Apple Music (`contentRating == 'clean'`) and explicit title markers
    (`(Clean)`, `(Edited)`) identify actual clean editions."""
    if explicit is True:
        return True
    if title and explicit_marker(title) is False:
        return False
    if explicit is False and source not in ("dz", "sp"):
        return False
    return None


def track_count(a: CatalogAlbum) -> int | None:
    return a.nb_tracks or (len(a.tracks) if a.tracks else None)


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

    if not same_kind(a, b):
        return no("kind", "Разный вид релиза")
    if track_count(a) and track_count(b) and track_count(a) != track_count(b):
        return no("count", "Разное число треков")
    if _upc(a) and _upc(b) and _upc(a) != _upc(b):
        return no("upc", "Разные штрихкоды")
    dated = _dates_told(a, b, people)
    if a.release_date and b.release_date and a.release_date != b.release_date and not dated:
        return no("day", "Вышли в разные дни")
    year_a, year_b = a.release_date.year if a.release_date else a.year, b.release_date.year if b.release_date else b.year
    if year_a and year_b and year_a != year_b and not dated:
        return no("year", "Вышли в разные годы")
    exp_a = effective_explicit(a.source, a.explicit, a.title)
    exp_b = effective_explicit(b.source, b.explicit, b.title)
    if exp_a is not None and exp_b is not None and exp_a != exp_b:
        return no("explicit", "Один с цензурой, другой без")
    if (versions.edition_marks(a.title) != versions.edition_marks(b.title)
            or not same_version(_release_version(a.title), _release_version(b.title))):
        return no("edition", "Разные издания")
    if a.tracks and b.tracks and len(a.tracks) == track_count(a) and len(b.tracks) == track_count(b):
        return _tracklist_veto(a, b, people)
    return None


def _tracklist_veto(a: CatalogAlbum, b: CatalogAlbum, people: artists.Reader | None = None) -> Verdict | None:
    """The two tracklists, both whole: every track paired with one of the other in order — by its recording code,
    else by its length (`identity.tracklists`) — or what parts them."""
    left, right = _ordered(a), _ordered(b)
    if (not left or len(left) != track_count(a) or len(right) != track_count(b)
            or len({t.ref for t in left}) != len(left) or len({t.ref for t in right}) != len(right)):
        return Verdict(False, "tracks", "Трек-лист неполный")
    if len(left) != len(right):
        return Verdict(False, "tracks", "Трек-листы расходятся")
    # both catalogs say the same of the whole release («explicit»): one marking a track of it so and the other not is
    # their own way of marking (Deezer and Yandex part on «Любовь и Ракеты, Ч.1»), not a clean cut of the release
    exp_a = effective_explicit(a.source, a.explicit, a.title)
    exp_b = effective_explicit(b.source, b.explicit, b.title)
    noise = {"explicit"} if exp_a is not None and exp_a == exp_b else set()
    for x, y in zip(left, right, strict=True):
        pair = recording_evidence(x, y, tolerance=TOLERANCE, people=people or artists.NOBODY_KNOWN)
        conflicts = set(pair.conflicts) - noise
        if "explicit" in conflicts:
            tx = effective_explicit(a.source, x.explicit, x.title)
            ty = effective_explicit(b.source, y.explicit, y.title)
            if tx is None or ty is None or tx == ty:
                conflicts.discard("explicit")
        if conflicts or (pair.duration_delta is None and not pair.same_recording):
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


def pixels(data: bytes) -> bytes:
    """A picture as little as it is compared (`same_picture`): 16×16, its colours."""
    with Image.open(io.BytesIO(data)) as image:
        if image.width * image.height > 16_000_000:
            raise ValueError("cover dimensions")
        square = ImageOps.fit(image.convert("RGB"), (16, 16), Image.Resampling.LANCZOS)
        return square.tobytes()


def same_picture(left: bytes | None, right: bytes | None) -> bool:
    """Two covers (`pixels`) that are one picture — however each catalog sized and compressed it."""
    return bool(left and right and len(left) == len(right)
                and sum(abs(x - y) for x, y in zip(left, right, strict=True)) <= 6 * len(left))


COVER_TTL_S = 180 * 86400  # a catalog's picture at one address does not change


async def cover_of(album: CatalogAlbum) -> bytes | None:
    """The release's cover as covers are compared (`pixels`), kept by its address: a pair of releases is compared at
    every look at an artist's page, the picture is fetched once."""

    url = album.cover_small_url or album.cover_url or ""
    if not allowed(url):
        return None
    key = f"cover-pixels:{url}"
    if (kept := await cache_get(key)) is not None:
        return bytes.fromhex(kept)
    data = await fetch_cover(url, max_bytes=2_000_000)
    if not data:  # not had now (the network, the catalog): asked again next time
        return None
    small = await asyncio.to_thread(pixels, data)
    await cache_set(key, small.hex(), COVER_TTL_S)
    return small


async def kept_cover(album: CatalogAlbum) -> bytes | None:
    for url in dict.fromkeys((album.cover_small_url, album.cover_url)):
        if not url or not allowed(url):
            continue
        if cached := await cache_get(f"cover-pixels:{url}"):
            return bytes.fromhex(cached)
        try:
            path = kept_path(url)
            return await asyncio.to_thread(lambda path=path: pixels(path.read_bytes()))
        except (OSError, ValueError) as e:
            log.debug("release_matches: unreadable kept cover %s: %r", url, e)
            continue
    return None


def _catalog_dates(a: CatalogAlbum, b: CatalogAlbum) -> bool:
    """The days two catalogs give may be one release's: a day apart, a week between two catalogs (Deezer's often
    later), or one of them only a year (January 1st)."""
    left, right = a.release_date, b.release_date
    if not left or not right:
        return False
    apart = abs((left - right).days)
    if a.source != b.source:
        return apart <= _CATALOG_DAYS or (left.year == right.year and any(day.month == day.day == 1 for day in (left, right)))
    return apart <= 1


def _same_content(a: CatalogAlbum, b: CatalogAlbum, people: artists.Reader | None) -> bool:
    """The two hold the same recordings: every track's code the same — or, of three tracks and more, every track
    named the same and as long to a second. A catalog dating a reissue by its new day («House Of Balloons
    (Original)», 2011 on Spotify and 2021 on Deezer) holds the release's own recordings: the dates are not
    believed then."""
    pairs = list(zip(_ordered(a), _ordered(b), strict=False))
    if not pairs or len(pairs) != track_count(a) or track_count(a) != track_count(b):
        return False
    if all(x.isrc and y.isrc and x.isrc.upper() == y.isrc.upper() for x, y in pairs):
        return True
    return len(pairs) >= 3 and all(
        normalize_title(x.title).text == normalize_title(y.title).text and x.duration_s and y.duration_s
        and abs(x.duration_s - y.duration_s) <= ROUNDING_S for x, y in pairs)


async def same_release(
    a: CatalogAlbum, b: CatalogAlbum, cover: Callable[[CatalogAlbum], Awaitable[bytes | None]],
    people: artists.Reader | None = None,
) -> Verdict:
    """Whether the two copies are one release, and by which rule — the first that holds, after the vetoes
    (`_veto`): one barcode; every track's code and the day; else, the tracks named alike or the day the same, one
    cover (as an address, as a picture: two pictures apart rule it out), a file heard as the other's track, the
    same recordings (dates not believed), the same names and lengths at near days."""
    if veto := _veto(a, b, people) or _tracklist_veto(a, b, people):  # the tracklists are wanted whole here
        return veto
    if _upc(a) and _upc(a) == _upc(b):
        return Verdict(True, "barcode", "Один штрихкод")
    same_day = a.release_date is not None and a.release_date == b.release_date
    if same_day and _all_codes(a, b, people):
        return Verdict(True, "codes", "У всех треков те же коды записи, вышли в один день")
    pairs = list(zip(_ordered(a), _ordered(b), strict=True))
    same_titles = all(normalize_title(x.title).text == normalize_title(y.title).text for x, y in pairs)
    if not same_titles and not same_day:
        return Verdict(False, "none", "Треки названы иначе, и вышли в разные дни")
    if (a.cover_small_url and a.cover_small_url == b.cover_small_url) or (a.cover_url and a.cover_url == b.cover_url):
        return Verdict(True, "cover", "Та же обложка")
    left_cover, right_cover = await asyncio.gather(cover(a), cover(b))
    if left_cover and right_cover:
        if same_picture(left_cover, right_cover):
            return Verdict(True, "cover", "Та же обложка")
        return Verdict(False, "cover", "Разные обложки")
    if same_titles and any(x.verified_audio_ref == y.ref or y.verified_audio_ref == x.ref for x, y in pairs):
        return Verdict(True, "heard", "Файл одного услышан как трек другого")
    # no cover to compare (the nightly look-through does not fetch them): the same tracks, named so and as long to
    # a second — of one artist's page, under one name — are one release, however few the tracks
    near_day = same_day or _catalog_dates(a, b)
    if not near_day or any(d and d.month == d.day == 1 for d in (a.release_date, b.release_date)):
        if same_titles and _same_content(a, b, people):
            return Verdict(True, "recordings", "Те же записи; даты каталогов не в счёт")
        return Verdict(False, "none", "Даты далеко друг от друга, а записи не те же")
    if same_titles and all(x.duration_s and y.duration_s and abs(x.duration_s - y.duration_s) <= ROUNDING_S
                           for x, y in pairs):
        return Verdict(True, "tracklist", "Те же названия и длины треков, близкие даты")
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
    head, *rest = sorted(group, key=_order)
    paired = track_groups(group)
    by_ref = {rows[0].ref: rows for rows in paired}
    title, others = readable(head.title, [*head.alternate_titles, *(a.title for a in rest)])
    explicit: bool | None = (
        True if any(a.explicit is True for a in group)
        else False if any(effective_explicit(a.source, a.explicit, a.title) is False for a in group)
        else head.explicit
    )
    upc = head.upc or next((a.upc for a in rest if a.upc), None)
    return head.model_copy(update={
        "title": title,
        "alternate_titles": others,
        "explicit": explicit,
        "upc": upc,
        "tracks": [combined_track(by_ref[t.ref]) for t in head.tracks] if head.tracks is not None and paired else head.tracks,
    })


def track_groups(group: list[CatalogAlbum]) -> list[list[CatalogTrack]]:
    return [list(tracks) for tracks in zip(*map(_ordered, sorted(group, key=_order)), strict=True)]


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


async def save_pairs(
    s: AsyncSession,
    pairs: list[tuple[CatalogAlbum, CatalogAlbum]],
    *,
    people: artists.Reader | None = None,
) -> bool:
    if not pairs:
        return False
    async with registry.write_lock:
        saved = await groups_for(s, (a.ref for pair in pairs for a in pair))
        verified = {frozenset((a.ref, b.ref)) for a, b in pairs}
        changed: dict[str, list[CatalogAlbum]] = {}
        for a, b in pairs:
            left, right = saved.get(a.ref, [a]), saved.get(b.ref, [b])
            refs_a, refs_b = {x.ref for x in left}, {x.ref for x in right}
            # two groups become one when a pair of them was proved one release here and nothing rules out any other
            # pair (`compatible`): a copy proved by one member of a group joins it though another member is written
            # in another language and has no cover at hand; a release proved alike to two editions bridges nothing
            # — the editions rule each other out
            if refs_a & refs_b or any(frozenset((x.ref, y.ref)) not in verified
                                      and not compatible(x, y, linked_profiles=True, people=people)
                                      for x in left for y in right):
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
        if a.source == b.source or b.ref in a.saved_peers:
            continue
        if a.edition_marks != b.edition_marks or not same_version(a.release_version, b.release_version):
            continue
        if a.n_tracks and b.n_tracks and a.n_tracks != b.n_tracks:
            continue
        if a.upc and b.upc and a.upc != b.upc:
            continue
        if a.explicit is not None and b.explicit is not None and a.explicit != b.explicit:
            continue
        if not (
            a.kind == b.kind
            or (a.source == "ym" and a.record_type == "album" and b.record_type == "ep")
            or (b.source == "ym" and b.record_type == "album" and a.record_type == "ep")
        ):
            continue
        prio = _pair_priority(a, b)
        if prio >= 4:
            continue
        if a.credited.isdisjoint(b.credited):
            continue
        date_mismatch = bool(a.release_date and b.release_date and a.release_date != b.release_date)
        year_mismatch = bool(a.year and b.year and a.year != b.year)
        if date_mismatch or year_mismatch:
            if not _catalog_dates(a.album, b.album):
                if not (a.album.tracks and b.album.tracks and _same_content(a.album, b.album, None)):
                    continue
        if a.has_full_tracks and b.has_full_tracks and _tracklist_veto(a.album, b.album, None) is not None:
            continue
        ranked.append((prio, a.album, b.album))
    ranked.sort(key=lambda item: item[0])
    return [(a, b) for _, a, b in ranked[:24]]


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
            if left and right and _same_artist(left, right, people) and left.source != right.source:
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
