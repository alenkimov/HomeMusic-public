"""A catalog's release tied to an album of the library as an edition of it (proposal «album_edition»): the
evidence that they are one release, the plan of what goes where, and doing it and taking it back."""

from __future__ import annotations

import asyncio
import re
from collections import defaultdict
from collections.abc import Iterable
from datetime import date

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.catalog import corrections, edition_filters, namesakes, registry, release_links
from app.catalog.identity import edition_version, edition_weights_matrix, match_edition_tracks
from app.catalog.models import CatalogAlbum, CatalogTrack
from app.catalog.release_editions import merge_release_editions, part_release_editions
from app.identity.recordings import Recording
from app.identity.tracklists import pair_positions_matrix
from app.library.artists import NOBODY_KNOWN, Reader, reader_of
from app.matching import versions
from app.matching.normalize import (
    clean_edition_marker,
    effective_explicit,
    normalize_artist,
    normalize_title,
    version_kind,
)
from app.matching.score import artist_sim
from app.models.accounts import User
from app.models.artists import ArtistRef
from app.models.catalog import ArtistCatalogRelease, CatalogRelease, CatalogReleaseRef
from app.models.library import AlbumSplitDismissal
from app.models.tidy import TidyProposal
from app.tidy.edition_recheck import (
    ReleaseChanges,
    edition_key,
    speed_version,
    whole_tracklist,
)
from app.tidy.outcome import After, Changed, NeedsReview

EDITION_SUFFIX = re.compile(r"\s+\([^()]+\)$")


SAME_RECORDING_WEIGHT = 8  # `edition_weight` of one recording by its code (8) or reference (12); below: by name


def _deluxe_track_sigs(
    track: CatalogTrack,
) -> tuple[tuple[str, tuple[str, ...], str], tuple[str, tuple[str, ...], str]]:
    nt = normalize_title(track.title)
    stem = nt.latin or nt.text
    raw_ver = (nt.version or "").casefold()
    vk = version_kind(nt.version)
    studio_tag = "studio" if (nt.version is None or vk == "remaster") else f"v:{raw_ver}"
    return (stem, nt.featured, raw_ver), (stem, nt.featured, studio_tag)


def _deluxe_pairs_confirmed(
    left: list[CatalogTrack],
    right: list[CatalogTrack],
    weights: list[list[int]],
    pairs: tuple[tuple[int, int], ...],
    *,
    same_recording_weight: int = SAME_RECORDING_WEIGHT,
) -> bool:
    if len(pairs) != len(left):
        return False
    left_names = [" ".join(a.title.casefold().split()) for a in left]
    right_names = [" ".join(b.title.casefold().split()) for b in right]
    left_sigs = [_deluxe_track_sigs(a) for a in left]
    right_sigs = [_deluxe_track_sigs(b) for b in right]

    def told(i: int, j: int) -> bool:
        row = [k for k, w in enumerate(weights[i]) if k != j and w]
        column = [k for k, r in enumerate(weights) if k != i and r[j]]
        if not row and not column:  # alone alike it
            return True
        others = [weights[i][k] for k in row] + [weights[k][j] for k in column]
        if weights[i][j] >= same_recording_weight and max(others) < same_recording_weight:
            return True  # the same recording by its code or reference, the rest alike by name only
        # named the same word for word, the rest otherwise: «I Eat Boys», not «I Eat Boys (feat. dodie)» beside it
        if (left_names[i] == right_names[j]
                and not any(left_names[i] == right_names[k] for k in row)
                and not any(left_names[k] == right_names[j] for k in column)):
            return True
        for slot in (0, 1):
            lsig = left_sigs[i][slot]
            if (
                lsig[0]
                and lsig == right_sigs[j][slot]
                and not any(lsig == right_sigs[k][slot] for k in row)
                and not any(left_sigs[k][slot] == right_sigs[j][slot] for k in column)
            ):
                return True
        return False

    return all(told(i, j) for i, j in pairs)


def subset_dates_close(target: CatalogAlbum, source: CatalogAlbum) -> bool:
    left, right = target.release_date, source.release_date
    if left and right:
        if abs((left - right).days) <= 45:
            return True
        return left.year == right.year and any(day.month == day.day == 1 for day in (left, right))
    year_t = left.year if left else target.year
    year_s = right.year if right else source.year
    return bool(year_t and year_s and year_t == year_s)


def _same_primary_artist(target: CatalogAlbum, source: CatalogAlbum, people: Reader | None) -> bool:
    reader = people if people is not None else NOBODY_KNOWN
    main_t, main_s = reader.main(target), reader.main(source)
    if main_t and main_s and main_t == main_s:
        return True
    at, as_ = normalize_artist(target.artist), normalize_artist(source.artist)
    return bool(at.text and as_.text and artist_sim(at, as_) >= 0.85)


def _subset_evidence(
    target: CatalogAlbum,
    source: CatalogAlbum,
    left: list[CatalogTrack],
    right: list[CatalogTrack],
    people: Reader | None = None,
) -> tuple[str | None, bool]:
    """Check whether unexpanded `source` is a strict regional/censored subset of unexpanded `target`."""
    if versions.expanded(target.title) or versions.expanded(source.title):
        return None, False
    if edition_filters.is_compilation_or_mix_album(target) or edition_filters.is_compilation_or_mix_album(source):
        return None, False
    if edition_filters.is_live_album(target) != edition_filters.is_live_album(source):
        return None, False
    if edition_filters.is_remix_album(target) != edition_filters.is_remix_album(source):
        return None, False
    if (versions.edition_marks(target.title) - {"remaster"}) != (versions.edition_marks(source.title) - {"remaster"}):
        return None, False
    if clean_edition_marker(target.title) is False and effective_explicit(source.source, source.explicit, source.title) is True:
        return None, False
    nt_t = normalize_title(versions.without_expanded(target.title))
    nt_s = normalize_title(versions.without_expanded(source.title))
    if not nt_t.text or (nt_t.latin or nt_t.text) != (nt_s.latin or nt_s.text):
        return None, False
    if not _same_primary_artist(target, source, people):
        return None, False
    small_n, large_n = len(right), len(left)
    diff = large_n - small_n
    if small_n < 3 or diff < 1 or diff > max(4, large_n // 5) or small_n * 5 < large_n * 3:
        return None, False
    if not subset_dates_close(target, source):
        return None, False
    weights = edition_weights_matrix(right, left, people)
    pairs = pair_positions_matrix(weights)
    rec_weight = SAME_RECORDING_WEIGHT
    if len(pairs) < small_n:
        reordered = match_edition_tracks(right, left, people, allow_reissue_isrc=False)
        if len(reordered) > len(pairs):
            pairs = reordered
    if len(pairs) < small_n:
        reissue_weights = edition_weights_matrix(right, left, people, allow_reissue_isrc=True)
        reissue_pairs = pair_positions_matrix(reissue_weights)
        if len(reissue_pairs) < small_n:
            reissue_reordered = match_edition_tracks(right, left, people, allow_reissue_isrc=True)
            if len(reissue_reordered) > len(reissue_pairs):
                reissue_pairs = reissue_reordered
        if len(reissue_pairs) > len(pairs):
            weights, pairs, rec_weight = reissue_weights, reissue_pairs, 80
    if len(pairs) == small_n:
        why = f"Неполное региональное издание · совпало треков {len(pairs)} из {small_n} · в полном издании на {diff} больше"
        return why, _deluxe_pairs_confirmed(right, left, weights, pairs, same_recording_weight=rec_weight)
    if small_n >= 10 and len(pairs) * 10 >= small_n * 9:
        why = f"Неполное региональное издание · совпало треков {len(pairs)} из {small_n} · в полном издании на {diff} больше"
        return why, False
    return None, False


def _evidence_and_confirmed(
    target: CatalogAlbum, source: CatalogAlbum, people: Reader | None = None,
) -> tuple[str | None, bool]:
    """Compute `(evidence_reason, confirmed_edition)` in a single weight-matrix pass."""
    if target.ref == source.ref:
        return None, False
    left, right = whole_tracklist(target), whole_tracklist(source)
    if target.record_type == source.record_type == "album":
        if not versions.expanded(source.title):
            return _subset_evidence(target, source, left, right, people)
        if edition_filters.is_compilation_or_mix_album(target) or edition_filters.is_compilation_or_mix_album(source):
            return None, False
        if edition_filters.is_live_album(target) != edition_filters.is_live_album(source):
            return None, False
        if versions.expanded(target.title):
            # Allow Deluxe -> Super Deluxe (expanded -> larger expanded) when distinct marks and strictly more tracks.
            if (len(right) <= len(left)
                    or versions.edition_marks(target.title) == versions.edition_marks(source.title)):
                return None, False
        nt_t = normalize_title(versions.without_expanded(target.title))
        nt_s = normalize_title(versions.without_expanded(source.title))
        if (nt_t.latin or nt_t.text) != (nt_s.latin or nt_s.text):
            return None, False
        if len(left) < 2 or len(right) < len(left):
            return None, False
        weights = edition_weights_matrix(left, right, people)
        pairs = pair_positions_matrix(weights)
        rec_weight = SAME_RECORDING_WEIGHT
        if len(pairs) < len(left):
            # Try strict-ISRC order-independent matching before relaxing ISRC conflicts so swapped tracks
            # pair by exact ISRC instead of being mis-paired by title in LCS order.
            reordered = match_edition_tracks(left, right, people, allow_reissue_isrc=False)
            if len(reordered) == len(left):
                pairs = reordered
        if len(pairs) < len(left):
            weights = edition_weights_matrix(left, right, people, allow_reissue_isrc=True)
            pairs = pair_positions_matrix(weights)
            rec_weight = 80
            if len(pairs) < len(left) or not _deluxe_pairs_confirmed(
                left, right, weights, pairs, same_recording_weight=rec_weight,
            ):
                reordered = match_edition_tracks(left, right, people, allow_reissue_isrc=True)
                if len(reordered) == len(left):
                    pairs = reordered
        if len(pairs) == len(left):
            extra = len(right) - len(left)
            why = f"Издание Deluxe · основных треков совпало {len(left)} · дополнительных треков {extra}"
            return why, _deluxe_pairs_confirmed(left, right, weights, pairs, same_recording_weight=rec_weight)
        return None, False
    if target.record_type == source.record_type == "single" and len(left) == len(right) == 1:
        target_name, target_kind = speed_version(left[0].title)
        source_name, source_kind = speed_version(right[0].title)
        target_kind = target_kind or speed_version(target.title)[1]
        source_kind = source_kind or speed_version(source.title)[1]
        exp_t = effective_explicit(target.source, left[0].explicit, left[0].title)
        exp_s = effective_explicit(source.source, right[0].explicit, right[0].title)
        if (target_name and (normalize_title(target_name).latin or target_name) == (normalize_title(source_name).latin or source_name)
                and target_kind is None and source_kind in {"sped up", "slowed"}
                and not (exp_t is not None and exp_s is not None and exp_t != exp_s)):
            valid_pair, dur_confirmed = edition_filters.valid_speed_single_pair(target, source, source_kind)
            if not valid_pair:
                return None, False
            why = f"Синглы с одной песней · оригинал и {source_kind}"
            confirmed = speed_version(right[0].title)[1] in {"sped up", "slowed"} and dur_confirmed
            return why, confirmed
    return None, False


def evidence(target: CatalogAlbum, source: CatalogAlbum, people: Reader | None = None) -> str | None:
    return _evidence_and_confirmed(target, source, people)[0]


def deluxe_confirmed(target: CatalogAlbum, source: CatalogAlbum, people: Reader | None = None) -> bool:
    """A Deluxe edition put with its album by itself: every track of the album has its one recording in the Deluxe,
    in the album's order, told from anything else there alike it — its pair is more alike than any other track of
    either: the same recording by its code where the rest is alike by name only, or the one named the same word for
    word where the rest is named otherwise («I Eat Boys», not «I Eat Boys (feat. dodie)» beside it); a song twice
    under one name is a person's to look at. The Deluxe's other tracks are its bonus tracks: the edition keeps them."""
    if not versions.expanded(source.title):
        return False
    why, confirmed = _evidence_and_confirmed(target, source, people)
    return bool(why) and confirmed


def subset_confirmed(target: CatalogAlbum, source: CatalogAlbum, people: Reader | None = None) -> bool:
    """A smaller regional/censored album folded into its fuller identically titled edition by itself."""
    if versions.expanded(source.title) or versions.expanded(target.title):
        return False
    why, confirmed = _evidence_and_confirmed(target, source, people)
    return bool(why and why.startswith("Неполное региональное издание") and confirmed)


def speed_confirmed(target: CatalogAlbum, source: CatalogAlbum, people: Reader | None = None) -> bool:
    """A single of a song sped up or slowed down, put with the single of the song by itself: the catalog names its
    one track the same song of the same artists, and nothing but the speed tells them apart (`evidence`) — the
    track's own name says so: one named as the original («Song» in «Song Sped Up») may be the original itself."""
    why, confirmed = _evidence_and_confirmed(target, source, people)
    return bool(why and why.startswith("Синглы с одной песней") and confirmed)


def confirmed_tie(show: dict) -> bool:
    return (show["confirmed_attachment"] or show.get("confirmed_edition", False)) and not show.get("manual_review", False)


def _part(album: CatalogAlbum, ident: int) -> dict:
    return {"id": ident, "title": album.title, "artist": album.artist, "source": album.source,
            "cover": album.cover_small_url or album.cover_url, "tracks": len(whole_tracklist(album)),
            "date": album.release_date.isoformat() if album.release_date else None}


async def artist_records(s: AsyncSession, artist_id: int, ids: set[int] | None = None, *, raw: bool = False,
                   include_attached: bool = False, require_tracks: bool = True) -> dict[int, list[CatalogAlbum]]:
    profiles = set(await s.scalars(select(ArtistRef.ref).where(ArtistRef.artist_id == artist_id)))
    if not profiles:
        return {}
    query = (
        select(ArtistCatalogRelease.profile_ref, CatalogRelease.id, CatalogReleaseRef.album_json)
        .join(CatalogReleaseRef, CatalogReleaseRef.ref == ArtistCatalogRelease.release_ref)
        .join(CatalogRelease, CatalogRelease.id == CatalogReleaseRef.release_id)
        .where(ArtistCatalogRelease.profile_ref.in_(profiles),
               CatalogRelease.merged_into_id.is_(None),
               CatalogReleaseRef.album_json.is_not(None))
        .order_by(CatalogRelease.id, CatalogReleaseRef.ref)
    )
    if require_tracks:
        query = query.where(CatalogReleaseRef.has_tracks.is_(True))
    if not include_attached:
        query = query.where(CatalogRelease.edition_of_id.is_(None))
    rows = await s.execute(query if ids is None else query.where(CatalogRelease.id.in_(ids)))
    albums: dict[int, list[CatalogAlbum]] = {}
    seen = set()
    for profile, ident, snapshot in rows:
        if not isinstance(snapshot, dict) or not all(snapshot.get(k) for k in ("ref", "source", "id", "artist")):
            continue
        album = CatalogAlbum.model_validate(snapshot)
        # the artist's: theirs first, or one of the artists of the whole release (a joint single a catalog files
        # under the other one) — as their discography shows it; not a compilation with one track of theirs
        if (album.ref not in seen and ({album.artist_ref, *(album.artist_refs or [])} & profiles)
                and album.ref not in namesakes.of(profile)
                and (not require_tracks or whole_tracklist(album))):
            albums.setdefault(ident, []).append(album)
            seen.add(album.ref)
    if raw:
        return albums
    fixed = iter(await corrections.albums(s, (album for copies in albums.values() for album in copies)))
    return {ident: [next(fixed) for _ in copies] for ident, copies in albums.items()}


def _warning(album: CatalogAlbum, siblings: list[CatalogAlbum], target: CatalogAlbum, people: Reader | None = None) -> str | None:
    """What makes the release doubtful: another release of the same name and edition mark whose catalog labels a
    track's version kind otherwise."""
    _ = people
    name = normalize_title(album.title)
    exp_a = versions.expanded(album.title)
    for other in siblings:
        theirs = normalize_title(other.title)
        if (other.ref in (album.ref, target.ref) or name.text != theirs.text
                or exp_a != versions.expanded(other.title)
                or (name.version or "").casefold() != (theirs.version or "").casefold()
                or len(whole_tracklist(album)) != len(whole_tracklist(other))):
            continue
        for track, peer in zip(whole_tracklist(album), whole_tracklist(other), strict=True):
            if (edition_version(track) and edition_version(track) != edition_version(peer)
                    and normalize_title(track.title).text == normalize_title(peer.title).text):
                return f"В похожем издании иначе подписана версия трека «{track.title}»"
    return None


async def _attached_targets(s: AsyncSession, albums: dict[int, CatalogAlbum]) -> tuple[dict[int, CatalogAlbum], set[int]]:
    ids = {ident for ident, album in albums.items() if album.record_type == "album"}
    rows = (await s.scalars(select(CatalogRelease).where(
        (CatalogRelease.id.in_(ids) | CatalogRelease.edition_of_id.in_(ids)), CatalogRelease.album_json.is_not(None),
    ).order_by(CatalogRelease.id))).all() if ids else []
    children: dict[int, list[CatalogRelease]] = {}
    for row in rows:
        if row.edition_of_id in ids:
            children.setdefault(row.edition_of_id, []).append(row)
    roots = {row.id: row for row in rows if row.id in ids}
    fixed = await corrections.albums(s, [release_links.edition_snapshot(row) for row in roots.values()])
    albums = {
        ident: (await registry.combined_edition(s, [row, *children[ident]], include_attached=False)
                if ident in children else snapshot)
        for (ident, row), snapshot in zip(roots.items(), fixed, strict=True)
    }
    return await registry.with_copy_codes(s, albums), {
        ident for ident, group in children.items()
        if any((row.album_json or {}).get("record_type") == "album" for row in group)
    }


def _studio_albums(albums: dict[int, CatalogAlbum], candidates: set[int], people: Reader | None = None,
                   *, rec_cache: dict[int, Recording] | None = None) -> dict[int, CatalogAlbum]:
    tracks = defaultdict(list)
    for ident, album in albums.items():
        if album.release_date:
            for track in album.tracks or []:
                tracks[normalize_title(track.title).text].append((ident, track))
    result = {}
    for ident, album in albums.items():
        if ident not in candidates or edition_filters.is_compilation_or_mix_album(album):
            continue
        copied = set()
        earlier_titles = set()
        name = normalize_title(EDITION_SUFFIX.sub("", album.title)).text
        if album.release_date:
            for track in album.tracks or []:
                for other, prior in tracks[normalize_title(track.title).text]:
                    previous = albums[other]
                    earlier = normalize_title(EDITION_SUFFIX.sub("", previous.title)).text
                    if (earlier != name and previous.release_date is not None
                            and (album.release_date - previous.release_date).days >= 90
                            and release_links.recording_weight(prior, track, people, rec_cache=rec_cache)):
                        copied.add(track.ref)
                        earlier_titles.add(earlier)
        if len(earlier_titles) < 2 or len(copied) < max(4, len(album.tracks or []) // 2):
            result[ident] = album
    return result


def _attachment(single: CatalogAlbum, albums: dict[int, CatalogAlbum], grouped: set[int],
                people: Reader | None = None,
                *,
                all_albums: Iterable[CatalogAlbum] = (),
                album_indexes: dict[int, release_links.AlbumIndex] | None = None,
                rec_cache: dict[int, Recording] | None = None) -> tuple[int, str] | None:
    single_is_live = edition_filters.is_live_release_or_single(single)
    claimed_by_live_lp = (
        edition_filters.has_matching_live_album(single, all_albums or albums.values())
        if single_is_live
        else False
    )
    candidates: dict[int, list[release_links.Match]] = {}
    for ident, album in albums.items():
        target_is_live = edition_filters.is_live_album(album)
        if target_is_live and not single_is_live:
            continue
        if not target_is_live and single_is_live and claimed_by_live_lp:
            continue
        pairs = release_links.matches(
            album, single, people,
            index=album_indexes.get(ident) if album_indexes is not None else None,
            rec_cache=rec_cache,
        )
        if pairs:
            candidates[ident] = pairs
    if not candidates:
        return None
    non_remix = [ident for ident in candidates if not edition_filters.is_remix_album(albums[ident])]
    if non_remix and len(non_remix) < len(candidates):
        candidates = {ident: candidates[ident] for ident in non_remix}
    titles = {ident: normalize_title(albums[ident].title).text for ident in candidates}
    for ident in list(candidates):
        shorter = normalize_title(EDITION_SUFFIX.sub("", versions.without_expanded(albums[ident].title))).text
        if any(other != ident and titles[other] == shorter and (
            shorter != titles[ident] or (versions.expanded(albums[ident].title) and not versions.expanded(albums[other].title))
        ) for other in candidates):
            del candidates[ident]
    dates: dict[str, date] = {}
    for title in {titles[i] for i in candidates}:
        title_dates = [d for i in candidates if titles[i] == title and (d := albums[i].release_date) is not None]
        if title_dates:
            dates[title] = min(title_dates)
    if len(dates) > 1 and len(dates) == len({titles[i] for i in candidates}):
        earliest = min(dates.values())
        candidates = {i: pairs for i, pairs in candidates.items() if (dates[titles[i]] - earliest).days < 90}
    if len({titles[i] for i in candidates}) != 1:
        return None

    def rank(ident: int) -> tuple[int, bool]:
        return sum(pair.weight for pair in candidates[ident]), ident in grouped

    order = sorted(candidates, key=rank, reverse=True)
    if len(order) > 1 and rank(order[0]) == rank(order[1]):
        return None
    ident = order[0]
    pairs = candidates[ident]
    same = sum(pair.label is None for pair in pairs)
    extra = len(pairs) - same
    reason = "Релиз к альбому" if single.record_type == "ep" else "Сингл к альбому"
    return ident, f"{reason} · совпало {same} · новых версий {extra}"


def _plan_cpu(
    records: dict[int, list[CatalogAlbum]],
    albums: dict[int, CatalogAlbum],
    keys: dict[int, set[str]],
    candidates: list[tuple[int, CatalogAlbum]],
    raw_targets: dict[int, CatalogAlbum],
    grouped: set[int],
    target_keys: dict[int, set[str]],
    people: Reader,
    wanted: set[str],
) -> tuple[
    dict[int, CatalogAlbum],
    dict[int, tuple[int, str]],
    dict[int, tuple[int, CatalogAlbum, str, bool]],
    dict[tuple[str, str], list[CatalogAlbum]],
]:
    """Run the CPU-heavy matching core of `plan()` off the asyncio event loop."""
    rec_cache: dict[int, Recording] = {}
    targets = _studio_albums(raw_targets, {ident for ident, tkeys in target_keys.items() if tkeys & wanted},
                             people, rec_cache=rec_cache)
    album_indexes = {ident: release_links.AlbumIndex(album, people) for ident, album in targets.items()}
    originals: dict[tuple[str, str], list[tuple[int, CatalogAlbum]]] = {}
    expanded_targets: dict[tuple[str, str], list[tuple[int, CatalogAlbum]]] = {}
    editions: dict[tuple[str, str], list[CatalogAlbum]] = {}
    for ident, album in albums.items():
        key = edition_key(album)
        if not key:
            continue
        editions.setdefault(key, []).append(album)
        if not (versions.expanded(album.title) or speed_version(album.title)[1]):
            originals.setdefault(key, []).append((ident, album))
        elif album.record_type == "album" and versions.expanded(album.title):
            expanded_targets.setdefault(key, []).append((ident, album))

    attached_cands: dict[int, tuple[int, str]] = {}
    edition_cands: dict[int, tuple[int, CatalogAlbum, str, bool]] = {}
    for ident, album in candidates:
        if album.record_type in release_links.SHORT_RELEASES and targets:
            sub_targets = {i: target for i, target in targets.items() if target_keys[i] & keys[ident]}
            if sub_targets:
                attached = _attachment(album, sub_targets, grouped, people,
                                       all_albums=raw_targets.values(),
                                       album_indexes=album_indexes, rec_cache=rec_cache)
                if attached is not None:
                    attached_cands[ident] = attached
        key = edition_key(album)
        matched_editions: list[tuple[int, CatalogAlbum, str, bool]] = []
        # Prefer folding into an unexpanded original album; if none matches, allow folding into a smaller expanded edition.
        for pool in (originals.get(key, []), expanded_targets.get(key, [])):
            for target_id, target in pool:
                if ident == target_id:
                    continue
                best_why: str | None = None
                is_conf = False
                for a in records[target_id]:
                    for b in records[ident]:
                        why, conf = _evidence_and_confirmed(a, b, people)
                        if why:
                            if best_why is None:
                                best_why = why
                            if conf:
                                is_conf = True
                                break
                    if is_conf:
                        break
                if best_why is not None:
                    matched_editions.append((target_id, target, best_why, is_conf))
            if matched_editions:
                break
        if len(matched_editions) == 1:
            edition_cands[ident] = matched_editions[0]
        elif len(matched_editions) > 1 and album.record_type == "album":
            # Multiple unmerged copies of the same base album (e.g. original + Remastered) all match 100% of their
            # tracks inside this Deluxe/Expanded edition: pick the canonical target deterministically.
            edition_cands[ident] = min(
                matched_editions,
                key=lambda m: (
                    0 if not versions.expanded(m[1].title) else 1,
                    0 if not versions.edition_marks(m[1].title) else 1,
                    0 if m[3] else 1,
                    -max((len(whole_tracklist(r)) for r in records.get(m[0], ())), default=len(whole_tracklist(m[1]))),
                    -len(records.get(m[0], ())),
                    m[1].release_date or date.max,
                    m[0],
                ),
            )
    return targets, attached_cands, edition_cands, editions


async def plan(s: AsyncSession, records: dict[int, list[CatalogAlbum]], *, affected: set[int] | None = None,
               changes: ReleaseChanges | None = None, allow_attachments: bool = True,
               ) -> tuple[set[int] | None, list[tuple[int, int, str, dict]]]:
    albums = {ident: copies[0] for ident, copies in records.items()}
    keys = {ident: set().union(*(release_links.recording_keys(album) for album in copies)) for ident, copies in records.items()}
    subjects = affected
    if affected is not None and changes is not None:
        current = changes.model_copy(deep=True)
        for ident in affected:
            for album in records.get(ident, []):
                current.include(album)
        related = current.album_recordings | {key for ident, album in albums.items() if album.record_type == "album"
                                              and keys[ident] & current.album_recordings for key in keys[ident]}
        subjects = affected | {ident for ident, album in albums.items()
                               if edition_key(album) in current.edition_keys or (
                                   album.record_type in release_links.SHORT_RELEASES and keys[ident] & related)}
    candidates = [(ident, album) for ident, album in albums.items() if subjects is None or ident in subjects]
    wanted = {key for ident, album in candidates if album.record_type in release_links.SHORT_RELEASES for key in keys[ident]}
    raw_targets, grouped = await _attached_targets(s, albums) if wanted and allow_attachments else ({}, set())
    target_keys = {ident: release_links.recording_keys(album) for ident, album in raw_targets.items()}
    # who is who on all of them, as the Hub knows: one artist under every name and catalog record of theirs
    people = await reader_of(s, [*(a for copies in records.values() for a in copies), *raw_targets.values()])

    targets, attached_cands, edition_cands, editions = await asyncio.to_thread(
        _plan_cpu, records, albums, keys, candidates, raw_targets, grouped, target_keys, people, wanted,
    )

    # Batch-load CatalogRelease roots and their edition children for all attached single candidates in 1 query.
    children_by_root: dict[int, list[CatalogRelease]] = {}
    if attached_cands:
        att_ids = list(attached_cands)
        rel_rows = list(await s.scalars(select(CatalogRelease).where(
            CatalogRelease.id.in_(att_ids) | CatalogRelease.edition_of_id.in_(att_ids)
        ).order_by(CatalogRelease.id)))
        roots_map = {r.id: r for r in rel_rows if r.id in attached_cands}
        kids_map: dict[int, list[CatalogRelease]] = defaultdict(list)
        for r in rel_rows:
            if r.edition_of_id in attached_cands:
                kids_map[r.edition_of_id].append(r)
        for ident, root in roots_map.items():
            children_by_root[ident] = [root, *kids_map.get(ident, [])]

    if edition_cands:
        cand_ids = {i for ident, (target_id, _, _, _) in edition_cands.items() for i in (ident, target_id)}
        rejected_pairs: set[tuple[int, int]] = set()
        for sid, to_json in (await s.execute(
            select(TidyProposal.subject_id, TidyProposal.to_json).where(
                TidyProposal.kind == "album_edition",
                TidyProposal.state.in_(("rejected", "reverted")),
                TidyProposal.subject_id.in_(cand_ids),
            )
        )).all():
            into = (to_json or {}).get("into")
            if isinstance(into, int):
                rejected_pairs.add((int(sid), into))
                rejected_pairs.add((into, int(sid)))
        alb_by_rel = dict((await s.execute(
            select(CatalogRelease.id, CatalogRelease.album_id).where(
                CatalogRelease.id.in_(cand_ids),
                CatalogRelease.album_id.is_not(None),
            )
        )).all())
        involved_album_ids = set(alb_by_rel.values())
        dismissed_groups = (
            [
                set(ids)
                for ids in await s.scalars(
                    select(AlbumSplitDismissal.album_ids).where(
                        AlbumSplitDismissal.album_ids.overlap(list(involved_album_ids))
                    )
                )
                if ids
            ]
            if involved_album_ids
            else []
        )
        edition_cands = {
            ident: match
            for ident, match in edition_cands.items()
            if (ident, match[0]) not in rejected_pairs
            and not (
                (a := alb_by_rel.get(ident)) is not None
                and (b := alb_by_rel.get(match[0])) is not None
                and a != b
                and any(a in grp and b in grp for grp in dismissed_groups)
            )
        }

    proposals: list[tuple[int, int, str, dict]] = []
    for ident, album in candidates:
        key = edition_key(album)
        if ident in attached_cands:
            target_id, reason = attached_cands[ident]
            children = children_by_root.get(ident)
            if not children:
                continue
            target = targets[target_id]
            pairs = await release_links.match_editions(s, target, children)
            if pairs:
                proof = await release_links.attachment_evidence(s, target, children, pairs)
                warning = await asyncio.to_thread(_warning, album, editions.get(key, []), albums[target_id], people)
                show = {
                    "source_edition": _part(album, ident),
                    "target_edition": _part(albums[target_id], target_id),
                    "attachment": True,
                    "edition_warning": warning,
                    "confirmed_attachment": proof.confirmed and not warning,
                    "confirmed_edition": False,
                    "spotify_isrc_refs": sorted(proof.missing_spotify_refs) if not warning else [],
                }
                proposals.append((ident, target_id, reason, show))
                continue
        if ident in edition_cands:
            target_id, target, reason, confirmed_ed = edition_cands[ident]
            warning = await asyncio.to_thread(_warning, album, editions.get(key, []), target, people)
            show = {
                "source_edition": _part(album, ident),
                "target_edition": _part(target, target_id),
                "attachment": False,
                "edition_warning": warning,
                "confirmed_attachment": False,
                "confirmed_edition": not warning and confirmed_ed,
                "spotify_isrc_refs": [],
            }
            proposals.append((ident, target_id, reason, show))
    return subjects, proposals


async def now(s: AsyncSession, proposal: TidyProposal) -> dict | None:
    artist_id, target = proposal.was_json["artist_id"], proposal.to_json["into"]
    records = await artist_records(s, artist_id, {proposal.subject_id, target})
    if proposal.was_json.get("attachment") and records.get(target) and records.get(proposal.subject_id):
        root = await s.get_one(CatalogRelease, target)
        source = await s.get_one(CatalogRelease, proposal.subject_id)
        album = await registry.combined_edition(s, await registry.editions(s, root), include_attached=False)
        if edition_filters.is_compilation_or_mix_album(album):
            return None
        src_is_live = any(edition_filters.is_live_release_or_single(s_alb) for s_alb in records[proposal.subject_id])
        if edition_filters.is_live_album(album) and not src_is_live:
            return None
        return proposal.was_json if await release_links.match_editions(s, album, await registry.editions(s, source)) else None
    people = await reader_of(s, [a for copies in records.values() for a in copies])
    if any(evidence(a, b, people) for a in records.get(target, []) for b in records.get(proposal.subject_id, [])):
        return proposal.was_json
    return None


async def now_batch(s: AsyncSession, proposals: list[TidyProposal]) -> dict[int, bool]:
    """Batch evaluation of `now(s, p) == p.was_json` for `album_edition`, grouped by `artist_id`."""
    out: dict[int, bool] = {}
    by_artist: dict[int, list[TidyProposal]] = defaultdict(list)
    for p in proposals:
        aid = (p.was_json or {}).get("artist_id")
        if isinstance(aid, int):
            by_artist[aid].append(p)
        else:
            out[p.id] = False
    for artist_id, group in by_artist.items():
        rel_ids = {i for p in group for i in (p.subject_id, int(p.to_json["into"]))}
        records = await artist_records(s, artist_id, rel_ids)
        ed_props = [p for p in group if not (p.was_json or {}).get("attachment")]
        att_props = [p for p in group if (p.was_json or {}).get("attachment")]
        if ed_props:
            people = await reader_of(s, [a for copies in records.values() for a in copies])
            for p in ed_props:
                target = int(p.to_json["into"])
                ok = any(evidence(a, b, people) for a in records.get(target, []) for b in records.get(p.subject_id, []))
                out[p.id] = ok
        if att_props:
            need_ids = {
                i for p in att_props
                if records.get(int(p.to_json["into"])) and records.get(p.subject_id)
                for i in (p.subject_id, int(p.to_json["into"]))
            }
            rel_rows = list(await s.scalars(select(CatalogRelease).where(
                CatalogRelease.id.in_(need_ids) | CatalogRelease.edition_of_id.in_(need_ids)
            ).order_by(CatalogRelease.id))) if need_ids else []
            roots = {r.id: r for r in rel_rows if r.id in need_ids}
            kids: dict[int, list[CatalogRelease]] = defaultdict(list)
            for r in rel_rows:
                if r.edition_of_id in need_ids:
                    kids[r.edition_of_id].append(r)
            combined_cache: dict[int, CatalogAlbum] = {}
            for p in att_props:
                target = int(p.to_json["into"])
                if not (records.get(target) and records.get(p.subject_id)) or target not in roots or p.subject_id not in roots:
                    out[p.id] = False
                    continue
                if target not in combined_cache:
                    combined_cache[target] = await registry.combined_edition(
                        s, [roots[target], *kids.get(target, [])], include_attached=False,
                    )
                comb_target = combined_cache[target]
                src_is_live = any(edition_filters.is_live_release_or_single(s_alb) for s_alb in records[p.subject_id])
                if edition_filters.is_compilation_or_mix_album(comb_target) or (
                    edition_filters.is_live_album(comb_target) and not src_is_live
                ):
                    out[p.id] = False
                    continue
                source_eds = [roots[p.subject_id], *kids.get(p.subject_id, [])]
                out[p.id] = bool(await release_links.match_editions(s, comb_target, source_eds))
        await asyncio.sleep(0)
    return out


async def still_confirmed(s: AsyncSession, proposal: TidyProposal) -> bool:
    if not proposal.sure or proposal.show_json.get("manual_review"):
        return False
    records = await artist_records(s, proposal.was_json["artist_id"])
    _, proposals = await plan(s, records, affected={proposal.subject_id})
    return any(target == proposal.to_json["into"] and confirmed_tie(show) for _, target, _, show in proposals)


async def still_confirmed_batch(s: AsyncSession, proposals: list[TidyProposal]) -> dict[int, bool]:
    """Validate a batch of open `album_edition` proposals with at most one `plan()` per artist."""
    out: dict[int, bool] = {}
    by_artist: dict[int, list[TidyProposal]] = defaultdict(list)
    for p in proposals:
        if not p.sure or (p.show_json or {}).get("manual_review"):
            out[p.id] = False
            continue
        aid = (p.was_json or {}).get("artist_id")
        if not isinstance(aid, int):
            out[p.id] = False
            continue
        by_artist[aid].append(p)
    for artist_id, group in by_artist.items():
        records = await artist_records(s, artist_id)
        affected = {p.subject_id for p in group}
        _, planned = await plan(s, records, affected=affected)
        confirmed_pairs = {(ident, target) for ident, target, _, show in planned if confirmed_tie(show)}
        for p in group:
            out[p.id] = (p.subject_id, int(p.to_json["into"])) in confirmed_pairs
    return out


async def apply(s: AsyncSession, user: User, proposal: TidyProposal, after: After, skip: frozenset[str], *,
                automatic: bool = False) -> dict:
    try:
        target, undo = await merge_release_editions(s, user, proposal.to_json["into"], proposal.subject_id,
                                                   require_confirmed_attachment=automatic and bool(proposal.was_json.get("attachment")))
    except HTTPException as error:
        if automatic and error.status_code in (403, 404, 422):
            raise NeedsReview(str(error.detail)) from error
        raise
    if not undo:
        raise Changed("Эти издания уже объединены")
    after.scan = "library" in undo
    return {**undo, "release_id": target}


async def revert(s: AsyncSession, user: User, proposal: TidyProposal, after: After) -> None:
    after.scan = await part_release_editions(s, user, proposal.undo_json or {})
