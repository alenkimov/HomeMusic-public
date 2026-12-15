"""Fold confirmed Clean/Edited editions under their Explicit parent release and preserve their censored ISRCs.

A Clean edition (e.g. Apple Music `contentRating == 'clean'`, or a release titled `(Clean)`) has its own UPC and
different ISRCs on edited tracks. Keeping it as a separate card duplicates the album in discographies, while throwing
it away loses the Clean ISRCs. Folding it with `is_clean_edition=True` hides the duplicate card without appending
duplicate tracks and stores every Clean ISRC explicitly marked as censored so download matching rejects it immediately.
"""

from __future__ import annotations

import logging
from collections import defaultdict
from collections.abc import Iterable

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.catalog import registry
from app.catalog.models import CatalogAlbum, CatalogTrack
from app.catalog.release_matches import effective_explicit, same_kind, track_count
from app.identity import names
from app.library import artists
from app.matching import versions
from app.matching.normalize import clean_isrc, normalize_title
from app.models.base import utcnow
from app.models.catalog import CatalogCleanIsrc, CatalogRelease
from app.models.library import Track, TrackCatalogRef, TrackIsrc

log = logging.getLogger(__name__)

_CLEAN_DURATION_TOLERANCE_S = 5
_CLEAN_DATE_DAYS = 7


def _ordered_tracks(album: CatalogAlbum) -> list[CatalogTrack]:
    rows = list(album.tracks or [])
    if all(t.track_no for t in rows):
        rows.sort(key=lambda t: (t.disc_no or 1, t.track_no))
    return rows


def _base_key(album: CatalogAlbum) -> tuple[str, int] | None:
    count = track_count(album)
    if not count:
        return None
    title = artists.fold(normalize_title(versions.release_title(album.title)).text)
    if not title:
        return None
    return title, count


def _near_dates(explicit: CatalogAlbum, clean: CatalogAlbum) -> bool:
    left, right = explicit.release_date, clean.release_date
    if left and right:
        apart = abs((left - right).days)
        if apart <= _CLEAN_DATE_DAYS:
            return True
        return left.year == right.year and any(d.month == d.day == 1 for d in (left, right))
    year_a = left.year if left else explicit.year
    year_b = right.year if right else clean.year
    return bool(year_a and year_b and year_a == year_b)


def _is_clean_copy(explicit: CatalogAlbum, clean: CatalogAlbum) -> bool:
    if effective_explicit(clean.source, clean.explicit, clean.title) is False:
        return True
    return clean.source == explicit.source and clean.explicit is False


def clean_explicit_track_pairs(
    explicit: CatalogAlbum, clean: CatalogAlbum,
) -> list[tuple[CatalogTrack, CatalogTrack]] | None:
    """Pair tracks of an Explicit release and its confirmed Clean edition, or None if they don't match."""
    if explicit.ref == clean.ref or explicit.explicit is not True or not _is_clean_copy(explicit, clean):
        return None
    if not same_kind(explicit, clean):
        return None
    if (versions.edition_marks(explicit.title) != versions.edition_marks(clean.title)
            or names.version(versions.release_title(explicit.title)) != names.version(versions.release_title(clean.title))):
        return None
    if normalize_title(versions.release_title(explicit.title)).text != normalize_title(versions.release_title(clean.title)).text:
        return None
    left, right = _ordered_tracks(explicit), _ordered_tracks(clean)
    if not left or len(left) != track_count(explicit) or len(right) != track_count(clean) or len(left) != len(right):
        return None
    if not _near_dates(explicit, clean):
        return None
    for e_tr, c_tr in zip(left, right, strict=True):
        if normalize_title(e_tr.title).text != normalize_title(c_tr.title).text:
            return None
        if e_tr.duration_s and c_tr.duration_s and abs(e_tr.duration_s - c_tr.duration_s) > _CLEAN_DURATION_TOLERANCE_S:
            return None
    return list(zip(left, right, strict=True))


async def _record_clean_isrcs(
    s: AsyncSession,
    release_id: int,
    pairs: list[tuple[CatalogTrack, CatalogTrack]],
) -> int:
    rows: list[dict[str, object]] = []
    explicit_to_clean: dict[str, set[str]] = defaultdict(set)
    ref_to_clean: dict[str, set[str]] = defaultdict(set)
    now = utcnow()
    for e_tr, c_tr in pairs:
        c_code = clean_isrc(c_tr.isrc)
        e_code = clean_isrc(e_tr.isrc)
        if not c_code or (e_code and c_code == e_code):
            continue
        rows.append({
            "isrc": c_code,
            "explicit_isrc": e_code,
            "release_id": release_id,
            "clean_ref": c_tr.ref,
            "explicit_ref": e_tr.ref,
            "created_at": now,
        })
        if e_code:
            explicit_to_clean[e_code].add(c_code)
        if e_tr.ref:
            ref_to_clean[e_tr.ref].add(c_code)
    if not rows:
        return 0
    deduped = list({r["isrc"]: r for r in rows}.values())
    stmt = insert(CatalogCleanIsrc).values(deduped)
    await s.execute(stmt.on_conflict_do_update(
        index_elements=[CatalogCleanIsrc.isrc],
        set_={
            "explicit_isrc": stmt.excluded.explicit_isrc,
            "release_id": stmt.excluded.release_id,
            "clean_ref": stmt.excluded.clean_ref,
            "explicit_ref": stmt.excluded.explicit_ref,
        },
    ))

    # Sync censored ISRCs to any already-owned local library Track matching the explicit track.
    track_clean_pairs: list[tuple[int, str]] = []
    if explicit_to_clean:
        for tid, isrc in await s.execute(select(Track.id, Track.isrc).where(Track.isrc.in_(explicit_to_clean))):
            if isrc and (code := clean_isrc(isrc)) in explicit_to_clean:
                for c_code in explicit_to_clean[code]:
                    track_clean_pairs.append((tid, c_code))
    if ref_to_clean:
        for tid, ref in await s.execute(
            select(TrackCatalogRef.track_id, TrackCatalogRef.ref).where(TrackCatalogRef.ref.in_(ref_to_clean))
        ):
            for c_code in ref_to_clean.get(ref, ()):
                track_clean_pairs.append((tid, c_code))
    if track_clean_pairs:
        to_insert = list({code: {"isrc": code, "track_id": tid, "censored": True} for tid, code in track_clean_pairs}.values())
        await s.execute(insert(TrackIsrc).values(to_insert).on_conflict_do_nothing(index_elements=[TrackIsrc.isrc]))
    return len(deduped)


async def fold_clean_editions(s: AsyncSession, releases: dict[int, list[CatalogAlbum]]) -> int:
    """Fold standalone Clean editions under their matching Explicit releases and persist their censored ISRCs."""
    buckets: dict[tuple[str, int], list[int]] = defaultdict(list)
    for ident, copies in releases.items():
        keys = {k for album in copies if (k := _base_key(album)) is not None}
        for key in keys:
            buckets[key].append(ident)

    matches: list[tuple[int, int, list[tuple[CatalogTrack, CatalogTrack]]]] = []
    used_clean: set[int] = set()
    for group in buckets.values():
        if len(group) < 2:
            continue
        unique_ids = list(dict.fromkeys(group))
        explicit_ids = [i for i in unique_ids if any(a.explicit is True for a in releases[i])]
        if not explicit_ids:
            continue
        for cid in unique_ids:
            if cid in explicit_ids or cid in used_clean:
                continue
            clean_copies = releases[cid]
            if any(a.explicit is True for a in clean_copies):
                continue
            for eid in explicit_ids:
                paired: list[tuple[CatalogTrack, CatalogTrack]] | None = None
                for exp_album in releases[eid]:
                    if exp_album.explicit is not True:
                        continue
                    for cln_album in clean_copies:
                        if (hit := clean_explicit_track_pairs(exp_album, cln_album)) is not None:
                            paired = hit
                            break
                    if paired is not None:
                        break
                if paired is not None:
                    matches.append((eid, cid, paired))
                    used_clean.add(cid)
                    break

    if not matches:
        return 0

    await registry.lock_editions(s)
    ids = {i for eid, cid, _ in matches for i in (eid, cid)}
    rows = {r.id: r for r in await s.scalars(select(CatalogRelease).where(CatalogRelease.id.in_(ids)))}
    parents_with_children = set(await s.scalars(
        select(CatalogRelease.edition_of_id).where(CatalogRelease.edition_of_id.in_([cid for _, cid, _ in matches]))
    ))

    folded = 0
    for eid, cid, paired in matches:
        exp_row, cln_row = rows.get(eid), rows.get(cid)
        if exp_row is None or cln_row is None:
            continue
        if exp_row.merged_into_id is not None or exp_row.edition_of_id is not None:
            continue
        if cln_row.merged_into_id is not None or cln_row.edition_of_id is not None:
            continue
        if cln_row.album_id is not None or cid in parents_with_children:
            continue
        cln_row.edition_of_id = exp_row.id
        cln_row.is_clean_edition = True
        saved_codes = await _record_clean_isrcs(s, exp_row.id, paired)
        folded += 1
        log.info("clean edition %d folded into explicit release %d (%d censored ISRCs)", cid, eid, saved_codes)
    if folded:
        await s.flush()
    return folded


async def known_censored_isrcs(s: AsyncSession, codes: Iterable[str]) -> set[str]:
    """Return the subset of `codes` known to belong to Clean/Censored masters."""
    cleaned = {c for raw in codes if (c := clean_isrc(raw))}
    if not cleaned:
        return set()
    from_catalog = set(await s.scalars(select(CatalogCleanIsrc.isrc).where(CatalogCleanIsrc.isrc.in_(cleaned))))
    from_library = set(await s.scalars(
        select(TrackIsrc.isrc).where(TrackIsrc.isrc.in_(cleaned), TrackIsrc.censored.is_(True))
    ))
    return from_catalog | from_library
