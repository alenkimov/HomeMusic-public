"""Match releases across catalogs and keep their original names and tracklists."""

from __future__ import annotations

import asyncio
import io
import logging
import re
from collections import defaultdict
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass
from itertools import chain, combinations, product

from PIL import Image, ImageOps
from sqlalchemy import or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.catalog import registry
from app.catalog.credits import names as credit_names
from app.catalog.credits import preferred as preferred_credits
from app.catalog.identity import recording_evidence
from app.catalog.models import CatalogAlbum, CatalogTrack, SearchResults
from app.identity import names
from app.identity.recordings import ROUNDING_S
from app.identity.tracklists import TOLERANCE
from app.library import album_names, artists
from app.matching import versions
from app.matching.normalize import has_cyrillic, normalize_title
from app.models import Album, CatalogRelease, CatalogReleaseMatch, CatalogReleaseRef

log = logging.getLogger(__name__)
_ORDER = {"sp": 0, "dz": 1, "ym": 2}
def _order(a: CatalogAlbum) -> tuple[int, str]:
    return _ORDER.get(a.source, len(_ORDER)), a.ref


# letters a listener here does not read: Japanese, Chinese, Korean, Hebrew, Arabic, Thai…
_UNREAD = re.compile(r"[\u0590-\u08ff\u0e00-\u0eff\u1100-\u11ff\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af"
                     r"\uf900-\ufaff\uff66-\uff9f]")


def readability(title: str) -> int:
    """How well a name reads here: Cyrillic 0, Latin 1, written in other letters (Japanese, Korean…) 2."""
    if _UNREAD.search(title):
        return 2
    return 0 if has_cyrillic(title) else 1


def readable(title: str, names: Iterable[str]) -> tuple[str, list[str]]:
    """The name of a release (or a track) that is shown, of all the catalogs give it: the one that reads best
    («DecoMiku LIVE starring Hatsune Miku» of Deezer rather than «デコミク LIVE starring 初音ミク『Hello』» of Spotify,
    «Чёрная речка» rather than «Chernaya Rechka»); an equal one, the first. The rest are its other names."""
    candidates = [title, *(n for n in names if n.strip())]
    best = min(candidates, key=readability)
    return best, alternate_titles(best, candidates)


def alternate_titles(title: str, names: Iterable[str]) -> list[str]:
    unique = {artists.key(title): title}
    for name in names:
        if name.strip():
            unique.setdefault(artists.key(name), name)
    return list(unique.values())[1:]


# the days the catalogs may give one release: Deezer's often a few later
_CATALOG_DAYS = 7


def _upc(a: CatalogAlbum) -> str | None:
    value = (a.upc or "").strip()
    return (value.lstrip("0") or None) if value.isascii() and value.isdecimal() else None


def _kind(a: CatalogAlbum) -> str:
    return "single" if a.record_type == "ep" else a.record_type


def _count(a: CatalogAlbum) -> int | None:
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


def _veto(a: CatalogAlbum, b: CatalogAlbum, people: artists.Reader | None = None) -> Verdict | None:
    """What rules out that the two are one release, the first of it: what they say of themselves, then their
    tracklists where both are given whole."""
    def no(rule: str, why: str) -> Verdict:
        return Verdict(False, rule, why)

    if _kind(a) != _kind(b):
        return no("kind", "Разный вид релиза")
    if _count(a) and _count(b) and _count(a) != _count(b):
        return no("count", "Разное число треков")
    if _upc(a) and _upc(b) and _upc(a) != _upc(b):
        return no("upc", "Разные штрихкоды")
    dated = _dates_told(a, b, people)
    if a.release_date and b.release_date and a.release_date != b.release_date and not dated:
        return no("day", "Вышли в разные дни")
    year_a, year_b = a.release_date.year if a.release_date else a.year, b.release_date.year if b.release_date else b.year
    if year_a and year_b and year_a != year_b and not dated:
        return no("year", "Вышли в разные годы")
    if a.explicit is not None and b.explicit is not None and a.explicit != b.explicit:
        return no("explicit", "Один с цензурой, другой без")
    if (versions.edition_marks(a.title) != versions.edition_marks(b.title)
            or names.version(versions.release_title(a.title)) != names.version(versions.release_title(b.title))):
        return no("edition", "Разные издания")
    if a.tracks and b.tracks and len(a.tracks) == _count(a) and len(b.tracks) == _count(b):
        return _tracklist_veto(a, b, people)
    return None


def _tracklist_veto(a: CatalogAlbum, b: CatalogAlbum, people: artists.Reader | None = None) -> Verdict | None:
    """The two tracklists, both whole: every track paired with one of the other in order — by its recording code,
    else by its length (`identity.tracklists`) — or what parts them."""
    left, right = _ordered(a), _ordered(b)
    if (not left or len(left) != _count(a) or len(right) != _count(b)
            or len({t.ref for t in left}) != len(left) or len({t.ref for t in right}) != len(right)):
        return Verdict(False, "tracks", "Трек-лист неполный")
    if len(left) != len(right):
        return Verdict(False, "tracks", "Трек-листы расходятся")
    # both catalogs say the same of the whole release («explicit»): one marking a track of it so and the other not is
    # their own way of marking (Deezer and Yandex part on «Любовь и Ракеты, Ч.1»), not a clean cut of the release
    noise = {"explicit"} if a.explicit is not None and a.explicit == b.explicit else set()
    for x, y in zip(left, right, strict=True):
        pair = recording_evidence(x, y, tolerance=TOLERANCE, people=people or artists.NOBODY_KNOWN)
        if set(pair.conflicts) - noise or (pair.duration_delta is None and not pair.same_recording):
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


def _priority(a: CatalogAlbum, b: CatalogAlbum) -> int:
    if _upc(a) and _upc(a) == _upc(b):
        return 0
    if a.release_date and a.release_date == b.release_date:
        return 1 if artists.fold(a.title) != artists.fold(b.title) else 2
    if (a.year or a.release_date) and (b.year or b.release_date):
        return 3
    return 4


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


async def _cover(album: CatalogAlbum) -> bytes | None:
    """The release's cover as covers are compared (`pixels`), kept by its address: a pair of releases is compared at
    every look at an artist's page, the picture is fetched once."""
    from app.catalog.cache import cache_get, cache_set
    from app.covers import allowed, fetch_cover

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


async def _kept_cover(album: CatalogAlbum) -> bytes | None:
    from app.catalog.cache import cache_get
    from app.covers import allowed, kept_path

    for url in dict.fromkeys((album.cover_small_url, album.cover_url)):
        if not url or not allowed(url):
            continue
        if cached := await cache_get(f"cover-pixels:{url}"):
            return bytes.fromhex(cached)
        try:
            path = kept_path(url)
            return await asyncio.to_thread(lambda path=path: pixels(path.read_bytes()))
        except (OSError, ValueError):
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
    if not pairs or len(pairs) != _count(a) or _count(a) != _count(b):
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


async def _with_tracklists(s: AsyncSession, pairs: list[tuple[CatalogAlbum, CatalogAlbum]]
                           ) -> list[tuple[CatalogAlbum, CatalogAlbum]]:
    """The pairs, each copy with its tracklist whole: one given without it is asked of its catalog (a few at a time,
    a few in all) and kept with the copy (`CatalogReleaseRef.album_json`), so it is asked once. A copy whose
    tracklist cannot be had is left out — its pairs wait for another look."""
    from app.catalog.discographies import _snapshot
    from app.catalog.release_records import get_album

    whole = lambda a: bool(a.tracks) and len(a.tracks) == _count(a)  # noqa: E731
    wanted = list(dict.fromkeys(a.ref for pair in pairs for a in pair if not whole(a)))[:TRACKLIST_FETCHES]
    if not wanted:
        return [(a, b) for a, b in pairs if whole(a) and whole(b)]
    gate = asyncio.Semaphore(4)

    async def fetch(ref: str) -> CatalogAlbum | None:
        try:
            async with gate, asyncio.timeout(8):
                return await get_album(ref)
        except Exception as e:  # the catalog is away, or knows it no more: another look will ask
            log.info("release %s: no tracklist for comparison: %r", ref, e)
            return None

    got = {ref: album for ref, album in zip(wanted, await asyncio.gather(*(fetch(r) for r in wanted)), strict=True)
           if album is not None and whole(album)}
    if got:
        rows = (await s.execute(select(CatalogReleaseRef).where(CatalogReleaseRef.ref.in_(got)))).scalars().all()
        for row in rows:
            row.album_json = _snapshot(got[row.ref], row.album_json)
        await s.flush()

    def filled(a: CatalogAlbum) -> CatalogAlbum | None:
        if whole(a):
            return a
        full = got.get(a.ref)
        return a.model_copy(update={"tracks": full.tracks, "nb_tracks": full.nb_tracks}) if full else None

    out = []
    for a, b in pairs:
        left, right = filled(a), filled(b)
        if left and right:
            out.append((left, right))
    return out


async def consolidation_pairs(s: AsyncSession, releases: dict[int, list[CatalogAlbum]], *, fetch_covers: bool = False,
                              affected: set[int] | None = None) -> list[tuple[CatalogAlbum, CatalogAlbum]]:
    buckets: dict[tuple[str, str, int], list[tuple[int, CatalogAlbum]]] = defaultdict(list)
    for ident, copies in releases.items():
        for album in copies:
            # a copy whose catalog gave no tracklist with its artist's page (Yandex) is in its bucket too, by the
            # number of tracks it says it has: its tracklist is asked for when it has a pair to be compared with
            if _count(album):
                key = artists.fold(versions.release_title(album.title)), _kind(album), _count(album)
                buckets[key].append((ident, album))
    pairs = [(a, b) for bucket in buckets.values() if affected is None or any(i in affected for i, _ in bucket)
             for (left, a), (right, b) in combinations(bucket, 2) if left != right]
    if not pairs:
        return []
    pairs = await _with_tracklists(s, pairs)
    refs = {a.ref for pair in pairs for a in pair}
    saved = await groups_for(s, refs)
    people = await artists.reader_of(s, [a for pair in pairs for a in pair])
    owners = dict((await s.execute(
        select(CatalogReleaseRef.ref, CatalogRelease.album_id).join(CatalogRelease)
        .where(CatalogReleaseRef.ref.in_(refs))
    )).all())
    pictures: dict[str, asyncio.Task[bytes | None]] = {}
    cover_gate = asyncio.Semaphore(4)

    async def load(album: CatalogAlbum) -> bytes | None:
        async with cover_gate:
            try:
                async with asyncio.timeout(4):
                    return await _kept_cover(album) or (await _cover(album) if fetch_covers else None)
            except (OSError, ValueError, TimeoutError):
                return None

    async def cover(album: CatalogAlbum) -> bytes | None:
        if album.ref not in pictures:
            pictures[album.ref] = asyncio.create_task(load(album))
        return await pictures[album.ref]

    async def check(a: CatalogAlbum, b: CatalogAlbum) -> tuple[CatalogAlbum, CatalogAlbum] | None:
        if any(other.ref == b.ref for other in saved.get(a.ref, [])):
            return None
        if owners.get(a.ref) and owners.get(b.ref) and owners[a.ref] != owners[b.ref]:
            return None
        verdict = await same_release(a, b, cover, people)
        if verdict.one:
            log.info("releases %s and %s are one: %s", a.ref, b.ref, verdict.why)
            return a, b
        return None

    checked = await asyncio.gather(*(check(a, b) for a, b in pairs))
    return [pair for pair in checked if pair]


async def consolidate(s: AsyncSession, releases: dict[int, list[CatalogAlbum]], *, fetch_covers: bool = False,
                      affected: set[int] | None = None) -> bool:
    """Reconcile complete saved copies of a named edition, including duplicate provider IDs."""
    matches = await consolidation_pairs(s, releases, fetch_covers=fetch_covers, affected=affected)
    if not matches:
        return False
    await _save(s, matches)
    return True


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
    return head.model_copy(update={
        "title": title,
        "alternate_titles": others,
        "tracks": [combined_track(by_ref[t.ref]) for t in head.tracks] if head.tracks is not None and paired else head.tracks,
    })


def track_groups(group: list[CatalogAlbum]) -> list[list[CatalogTrack]]:
    return [list(tracks) for tracks in zip(*map(_ordered, sorted(group, key=_order)), strict=True)]


def combined_track(group: list[CatalogTrack]) -> CatalogTrack:
    head, *others = group
    credits = preferred_credits(group)
    spotify = next((t for t in group if t.source == "sp"), None)
    title, names = readable(head.title, [*head.alternate_titles, *(t.title for t in others)])
    return head.model_copy(update={
        "title": title,
        "alternate_titles": names,
        "artist": credits.artist,
        "artists": credit_names(credits),
        "artist_ref": credits.artist_ref,
        "artist_refs": credits.artist_refs,
        "credits_complete": credits.credits_complete,
        "isrc": next((t.isrc for t in group if t.isrc), None),
        **({"spotify_id": spotify.id, "spotify_plays": spotify.spotify_plays} if spotify else {}),
    })


def track_versions(group: list[CatalogAlbum], ref: str | None) -> list[CatalogTrack]:
    return next((rows for rows in track_groups(group) if any(t.ref == ref for t in rows)), [])


def _album_snapshot(album: CatalogAlbum) -> dict:
    snapshot = album.model_dump(mode="json")
    for track in snapshot["tracks"] or []:
        track.pop("spotify_plays", None)  # Counts keep their own expiry via the track audience API.
    return snapshot


async def _copy_names(s: AsyncSession, group: list[CatalogAlbum]) -> None:
    from app.library.tracks import bind_refs, tracks_by_refs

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
                await artists.add_title(s, track, item.title, "catalog")


async def _save(s: AsyncSession, pairs: list[tuple[CatalogAlbum, CatalogAlbum]]) -> None:
    if not pairs:
        return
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
                                      and not compatible(x, y, linked_profiles=True) for x in left for y in right):
                continue
            group = sorted([*left, *right], key=_order)
            changed.pop(left[0].ref, None)
            changed.pop(right[0].ref, None)
            changed[group[0].ref] = group
            saved.update((item.ref, group) for item in group)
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


async def discover(
    s: AsyncSession, albums: Iterable[CatalogAlbum], fetch: Callable[[CatalogAlbum], Awaitable[CatalogAlbum]],
    *, affected: set[str] | None = None,
) -> dict[str, list[CatalogAlbum]]:
    albums = list({a.ref: a for a in albums if a.source in _ORDER}.values())
    saved = await groups_for(s, (a.ref for a in albums))
    known = {a.ref: a for group in saved.values() for a in group}
    fresh = {a.ref: a for a in albums}
    candidates = list(({**fresh, **known} if affected is None else {**known, **fresh}).values())
    comparisons: Iterable[tuple[CatalogAlbum, CatalogAlbum]] = combinations(candidates, 2)
    if affected is not None:
        affected = affected | {a.ref for ref in affected for a in saved.get(ref, [])}
        touched = [a for a in candidates if a.ref in affected]
        untouched = [a for a in candidates if a.ref not in affected]
        comparisons = chain(combinations(touched, 2), product(touched, untouched))
    people = await artists.reader_of(s, candidates)
    pairs = [
        (a, b) for a, b in comparisons
        if not (a.ref in saved and any(p.ref == b.ref for p in saved[a.ref]))
        and _priority(a, b) < 4 and _same_artist(a, b, people) and compatible(a, b)
    ]
    if not pairs:
        return saved
    gate = asyncio.Semaphore(6)
    details: dict[str, asyncio.Task[CatalogAlbum | None]] = {}
    covers: dict[str, asyncio.Task[bytes | None]] = {}

    async def full(a: CatalogAlbum) -> CatalogAlbum | None:
        try:
            async with gate:
                return a if a.tracks else await fetch(a)
        except Exception as error:
            log.info("Release %s unavailable for comparison: %r", a.ref, error)
            return None

    async def cover(a: CatalogAlbum) -> bytes | None:
        try:
            async with gate:
                return await _cover(a)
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
        except Exception as error:
            log.info("Could not compare releases %s and %s: %r", a.ref, b.ref, error)
        return None

    async def picture(a: CatalogAlbum) -> bytes | None:
        if a.ref not in covers:
            covers[a.ref] = group.create_task(cover(a))
        return await covers[a.ref]

    # Keep catalog lookups bounded. A later request can verify releases whose metadata was unavailable.
    pairs = sorted(pairs, key=lambda pair: _priority(*pair))[:24]
    try:
        async with asyncio.timeout(9), asyncio.TaskGroup() as group:
            for a, b in pairs:
                for album in (a, b):
                    if album.ref not in details:
                        details[album.ref] = group.create_task(full(album))
            checks = [group.create_task(check(a, b)) for a, b in pairs]
    except TimeoutError:
        pass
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
    await _save(s, [(a, b) for a, b in matches
                    if len(alternatives[a.ref, b.source]) == len(alternatives[b.ref, a.source]) == 1])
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
