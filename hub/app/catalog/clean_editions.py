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

from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.catalog import registry
from app.catalog.models import CatalogAlbum, CatalogTrack
from app.catalog.release_matches import (
    _release_version,
    _same_upc,
    _strong_isrc_match,
    _titles_alike,
    effective_explicit,
    same_kind,
    track_count,
)
from app.library import artists
from app.matching import versions
from app.matching.normalize import clean_isrc, normalize_title, same_version
from app.models.base import utcnow
from app.models.catalog import CatalogCleanIsrc, CatalogRelease
from app.models.library import Track, TrackCatalogRef, TrackIsrc

log = logging.getLogger(__name__)

_CLEAN_DURATION_TOLERANCE_S = 5
_CLEAN_DATE_DAYS = 30


def _ordered_tracks(album: CatalogAlbum) -> list[CatalogTrack]:
    rows = list(album.tracks or [])
    if all(t.track_no for t in rows):
        rows.sort(key=lambda t: (t.disc_no or 1, t.track_no))
    return rows


def _base_key(album: CatalogAlbum) -> tuple[str, int] | None:
    count = track_count(album)
    if not count:
        return None
    nt = normalize_title(versions.release_title(album.title))
    title = nt.latin or artists.fold(nt.text)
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


def _is_trackless_clean_match(explicit: CatalogAlbum, clean: CatalogAlbum) -> bool:
    """Confirm a trackless Clean edition (e.g. Apple Music `contentRating == 'clean'` or `(Clean)` title)
    matches an Explicit release on near date, track count, kind, edition marks, and title."""
    if explicit.ref == clean.ref or explicit.explicit is not True:
        return False
    if effective_explicit(clean.source, clean.explicit, clean.title) is not False:
        return False
    if _same_upc(explicit, clean):
        return False
    if not same_kind(explicit, clean):
        return False
    if (versions.edition_marks(explicit.title) != versions.edition_marks(clean.title)
            or not same_version(_release_version(explicit.title), _release_version(clean.title))):
        return False
    if not _titles_alike(versions.release_title(explicit.title), versions.release_title(clean.title)):
        return False
    cnt = track_count(explicit)
    if not cnt or cnt != track_count(clean):
        return False
    return _near_dates(explicit, clean)


def _clean_tracks_compatible(
    left: list[CatalogTrack], right: list[CatalogTrack], *, confirmed_clean: bool, near_date: bool,
) -> bool:
    """Verify tracklists match for Explicit vs Clean, allowing shortened censored cuts and reissue date drift."""
    close_durs = 0
    shared_isrcs = 0
    all_tight_durs = True
    for e_tr, c_tr in zip(left, right, strict=True):
        if not _titles_alike(e_tr.title, c_tr.title):
            return False
        e_code, c_code = clean_isrc(e_tr.isrc), clean_isrc(c_tr.isrc)
        if e_code and c_code and e_code == c_code:
            shared_isrcs += 1
        if e_tr.duration_s and c_tr.duration_s:
            diff = abs(e_tr.duration_s - c_tr.duration_s)
            if diff > 2:
                all_tight_durs = False
            if diff <= _CLEAN_DURATION_TOLERANCE_S:
                close_durs += 1
            elif confirmed_clean and c_tr.duration_s < e_tr.duration_s and c_tr.explicit is not True:
                continue  # Censored track cut shorter than explicit master (e.g. explicit skit/outro removed).
            else:
                return False
        else:
            all_tight_durs = False
            close_durs += 1
    if not near_date:
        return confirmed_clean and len(left) >= 3 and all_tight_durs
    if close_durs == len(left):
        return True
    return shared_isrcs * 2 >= len(left) or (len(left) >= 3 and close_durs >= len(left) - max(1, len(left) // 4))


def clean_explicit_track_pairs(
    explicit: CatalogAlbum, clean: CatalogAlbum,
) -> list[tuple[CatalogTrack, CatalogTrack]] | None:
    """Pair tracks of an Explicit release and its confirmed Clean edition, or None if they don't match."""
    if explicit.ref == clean.ref or explicit.explicit is not True or not _is_clean_copy(explicit, clean):
        return None
    # Same UPC or 100% shared ISRCs means one master with a mis-tagged flag, NOT a Clean edition.
    if _same_upc(explicit, clean) or _strong_isrc_match(explicit, clean, require_all=True):
        return None
    if not same_kind(explicit, clean):
        return None
    if (versions.edition_marks(explicit.title) != versions.edition_marks(clean.title)
            or not same_version(_release_version(explicit.title), _release_version(clean.title))):
        return None
    if not _titles_alike(versions.release_title(explicit.title), versions.release_title(clean.title)):
        return None
    left, right = _ordered_tracks(explicit), _ordered_tracks(clean)
    if not left or len(left) != track_count(explicit) or len(right) != track_count(clean) or len(left) != len(right):
        return None
    confirmed_clean = effective_explicit(clean.source, clean.explicit, clean.title) is False
    if not _clean_tracks_compatible(left, right, confirmed_clean=confirmed_clean, near_date=_near_dates(explicit, clean)):
        return None
    return list(zip(left, right, strict=True))


async def _record_clean_isrcs(
    s: AsyncSession,
    release_id: int,
    pairs: list[tuple[CatalogTrack, CatalogTrack]],
    *,
    parent_isrcs: set[str] | frozenset[str] = frozenset(),
    clean_confirmed: bool = False,
) -> int:
    rows: list[dict[str, object]] = []
    explicit_to_clean: dict[str, set[str]] = defaultdict(set)
    ref_to_clean: dict[str, set[str]] = defaultdict(set)
    now = utcnow()
    for e_tr, c_tr in pairs:
        # Only tracks that are actually explicit on the Explicit edition and non-explicit on the Clean edition
        # carry censored Clean ISRCs (prevents poisoning non-explicit tracks on an Explicit album).
        if e_tr.explicit is not True or c_tr.explicit is True:
            continue
        c_code = clean_isrc(c_tr.isrc)
        e_code = clean_isrc(e_tr.isrc)
        if not c_code or c_code in parent_isrcs or (e_code and c_code == e_code):
            continue
        # Without a differing explicit ISRC, only trust an explicitly confirmed Clean master's track.
        if e_code is None and not (clean_confirmed and c_tr.explicit is False):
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


def _parent_isrcs(copies: list[CatalogAlbum]) -> set[str]:
    return {c for a in copies for t in (a.tracks or ()) if t.isrc and (c := clean_isrc(t.isrc))}


async def fold_clean_editions(s: AsyncSession, releases: dict[int, list[CatalogAlbum]]) -> int:
    """Fold standalone Clean editions under their matching Explicit releases and persist their censored ISRCs."""
    buckets: dict[tuple[str, int], list[int]] = defaultdict(list)
    for ident, copies in releases.items():
        keys = {k for album in copies if (k := _base_key(album)) is not None}
        for key in keys:
            buckets[key].append(ident)

    matches: list[tuple[int, int, list[tuple[CatalogTrack, CatalogTrack]], bool]] = []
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
                paired_confirmed = False
                trackless_ok = False
                # Prefer explicit copies carrying ISRCs (am/dz/sp) over ISRC-less copies (ym).
                exp_ordered = sorted(
                    (a for a in releases[eid] if a.explicit is True),
                    key=lambda a: (0 if any(t.isrc for t in (a.tracks or ())) else 1, a.ref),
                )
                for exp_album in exp_ordered:
                    for cln_album in clean_copies:
                        if (hit := clean_explicit_track_pairs(exp_album, cln_album)) is not None:
                            paired = hit
                            paired_confirmed = effective_explicit(cln_album.source, cln_album.explicit, cln_album.title) is False
                            break
                        if not trackless_ok and _is_trackless_clean_match(exp_album, cln_album):
                            trackless_ok = True
                    if paired is not None:
                        break
                if paired is not None or trackless_ok:
                    matches.append((eid, cid, paired or [], paired_confirmed))
                    used_clean.add(cid)
                    break

    if not matches:
        return 0

    await registry.lock_editions(s)
    ids = {i for eid, cid, _, _ in matches for i in (eid, cid)}
    rows = {r.id: r for r in await s.scalars(select(CatalogRelease).where(CatalogRelease.id.in_(ids)))}
    folded = 0
    for eid, cid, paired, paired_confirmed in matches:
        exp_row, cln_row = rows.get(eid), rows.get(cid)
        if exp_row is None or cln_row is None:
            continue
        if exp_row.merged_into_id is not None or exp_row.edition_of_id is not None:
            continue
        if cln_row.merged_into_id is not None or cln_row.edition_of_id is not None:
            continue
        if cln_row.album_id is not None:
            continue
        # Reparent any child editions of the Clean release and repoint any merged rows to the active Explicit root.
        await s.execute(
            update(CatalogRelease)
            .where(CatalogRelease.edition_of_id == cln_row.id)
            .values(edition_of_id=exp_row.id)
        )
        await s.execute(
            update(CatalogRelease)
            .where(CatalogRelease.merged_into_id == cln_row.id)
            .values(merged_into_id=exp_row.id)
        )
        cln_row.edition_of_id = exp_row.id
        cln_row.is_clean_edition = True
        saved_codes = await _record_clean_isrcs(
            s, exp_row.id, paired, parent_isrcs=_parent_isrcs(releases[eid]), clean_confirmed=paired_confirmed,
        )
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
